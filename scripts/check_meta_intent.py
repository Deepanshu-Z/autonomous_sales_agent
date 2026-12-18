"""Self-check: on Instagram / Facebook only course enquiries get a sales reply, someone who needs the team is told
"our team will reply" only if the Telegram alert really went out, and WhatsApp is untouched.
Offline: fake model, sender, Telegram, chat history and Redis; Supabase is switched off.
Run: python scripts/check_meta_intent.py
"""
import asyncio
import contextlib
import io
import json
import os
import sys
from types import SimpleNamespace

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

# Before any src import: .env points at the live database. load_dotenv never overrides what is already set.
for _key in ("SUPABASE_URL", "SUPABASE_KEY", "REDIS_URL", "UPSTASH_REDIS_REST_URL", "UPSTASH_REDIS_REST_TOKEN",
             "OPENROUTER_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
    os.environ[_key] = ""
os.environ["OPENAI_API_KEY"] = "offline-check"

from src.api import meta_routes
from src.core import conversation_handler as ch, intent_classifier as ic, lead_logger
from src.services import agent_handoff as ah, agent_summary, meta_client, redis_client
from src.state import chat_history, chat_state as cs
from src.workers import tasks

assert cs.supabase is None and chat_history.supabase is None, "the check must never reach the live database"

SENT, ALERTS, AI_TURNS, MODEL_CALLS, HISTORY, KV = [], [], [], [], {}, {}
TELEGRAM_UP, MODEL_UP = [True], [True]


# ── fakes ────────────────────────────────────────────────────────────────────
class _Redis:
    def get(self, k): return KV.get(k)
    def set(self, k, v, *a, **kw): KV[k] = v; return True
    def setex(self, k, ttl, v): KV[k] = v; return True
    def mget(self, keys): return [KV.get(k) for k in keys]
    def delete(self, *keys): [KV.pop(k, None) for k in keys]
    def hset(self, k, f, v): KV.setdefault(k, {})[f] = v; return 1  # the CRM kill switch is a Redis hash
    def hexists(self, k, f): return f in KV.get(k, {})
    def incr(self, k): KV[k] = KV.get(k, 0) + 1; return KV[k]
    def pipeline(self): return self
    def execute(self): return []
    def __getattr__(self, name): return lambda *a, **k: None


class _AsyncRedis:
    async def get(self, k): return KV.get(k)
    async def set(self, k, v, ex=None, nx=False): KV[k] = v; return True
    async def delete(self, k): KV.pop(k, None)


PITCH = ("Hello Sir, I’ve come across your recent edits and feel there’s room to make the content even more engaging "
         "and professional, especially for a business of your scale. I’d be happy to edit your videos if you’re interested.")
INTENTS = {  # what the model answers for each message
    PITCH: ("spam", "English"),
    "what are the fees?": ("course", "English"),
    "hi": ("greeting", "English"),
    "when do we get utsav photos": ("team", "English"),
    "mujhe call karo": ("team", "Hinglish"),
    "please check my page": ("ignore", "English"),
}


class _Model:
    async def ainvoke(self, messages):
        context = messages[1].content
        MODEL_CALLS.append(context)
        if not MODEL_UP[0]:
            raise RuntimeError("AI down")
        intent, language = INTENTS.get(context.split("LATEST message:\n", 1)[1], ("course", "English"))
        return SimpleNamespace(content=json.dumps({"intent": intent, "language": language}))


class _Telegram:
    def __init__(self, *a, **k): pass
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False

    async def post(self, url, json=None):
        if not TELEGRAM_UP[0]:
            return SimpleNamespace(status_code=500, text="down")
        ALERTS.append(json["text"])
        return SimpleNamespace(status_code=200, text="ok")


async def _send(phone, msg, *a, **k): SENT.append(msg); return True
async def _save_message(phone, role, text, *a, **k): HISTORY.setdefault(phone, []).append({"role": role, "content": text})
async def _history(phone, *a, **k): return [dict(t) for t in HISTORY.get(phone, [])]
async def _noop(*a, **k): return None
async def _assign(phone, agent): return ah.NOT_INTERAKT_CHANNEL if phone.startswith(("ig_", "fb_")) else ah.ASSIGNED


async def _ai_reply(phone, text, history, start_time=None, referral=None):
    """Stands in for the sales AI: it replies and arms the follow-up timer."""
    AI_TURNS.append(text)
    await _save_message(phone, "assistant", "AI reply")
    state = await cs.get_user_state_async(phone)
    cs.arm_followup_timer(state, topic="check")
    await cs.save_user_state_async(phone, state)


cs.redis_conn = chat_history.redis_conn = ah.redis_conn = _Redis()
redis_client.get_async_redis_connection = tasks.get_async_redis_connection = lambda: _AsyncRedis()
ic._get_classifier_llm = lambda: _Model()
agent_summary.httpx = SimpleNamespace(AsyncClient=_Telegram)
agent_summary.get_recent_history_async = tasks.get_recent_history_async = _history
tasks.save_message_async = ah.save_message_async = ch.save_message_async = _save_message
tasks.send_text_message_async = ah.send_text_message_async = ch.send_text_message_async = _send
tasks.log_message_async = ah.log_message_async = ch.log_message_async = _noop
tasks.assign_chat_to_agent_async = _noop
ah.assign_chat_to_agent_detailed_async = _assign
tasks.handle_ai_reply_async = _ai_reply
tasks.log_lead_action = lead_logger.log_lead_action = lambda *a, **k: None
meta_client.get_lead_name_async = _noop
os.environ["TELEGRAM_BOT_TOKEN"], os.environ["TELEGRAM_CHAT_ID"] = "secret-token", "-100"


# ── helpers ──────────────────────────────────────────────────────────────────
def reset():
    """Empty chats and records. State is kept in memory and in the fake Redis."""
    for box in (SENT, ALERTS, AI_TURNS, MODEL_CALLS, HISTORY, KV, cs._memory_sessions):
        box.clear()
    TELEGRAM_UP[0] = MODEL_UP[0] = True


def fresh(phone, history=None, **state):
    reset()
    if history:
        HISTORY[phone] = list(history)
    cs.save_user_state(phone, {**cs.get_user_state(phone), **state})


def dm(phone, text, referral=None):
    for box in (SENT, ALERTS, AI_TURNS, MODEL_CALLS):
        box.clear()
    asyncio.run(tasks._execute_pipeline_async(phone, text, referral or {}))


def muted(phone): return bool(cs.is_escalated(phone))
def follow_up_due(phone): return cs.get_user_state(phone).get("next_followup_due_at")


LINE, LINE_HINGLISH = tasks._TEAM_WILL_REPLY["english"], tasks._TEAM_WILL_REPLY["hinglish"]
IG, WA = "ig_100", "919999000111"
ASKED = [{"role": "user", "content": "x"}, {"role": "assistant", "content": "y"}]

# ── 1. course enquiry: as today ──────────────────────────────────────────────
fresh(IG)
dm(IG, "what are the fees?")
assert AI_TURNS == ["what are the fees?"] and not ALERTS and not muted(IG) and follow_up_due(IG), (AI_TURNS, ALERTS)

# ── 2. "hi" with no course: one reply, no follow-ups; then silence ───────────
fresh(IG)
dm(IG, "hi")
assert AI_TURNS == ["hi"] and not ALERTS and not muted(IG) and follow_up_due(IG) is None, (AI_TURNS, follow_up_due(IG))
dm(IG, "hi")
assert not (AI_TURNS or SENT or ALERTS) and not muted(IG), (AI_TURNS, SENT)
fresh(IG, course="kathak", history=ASKED)  # "hi" in a course chat is part of it
dm(IG, "hi")
assert AI_TURNS == ["hi"] and follow_up_due(IG), AI_TURNS
fresh(IG, history=[{"role": "user", "content": "For yoga classes"}, ASKED[1]])  # named a course, none saved
dm(IG, "hi")
assert AI_TURNS == ["hi"] and follow_up_due(IG), "naming a course counts"
fresh(IG)  # someone who commented on a class post and now says "hi" is a course lead
KV[f"meta_commenter:{IG}"] = json.dumps({"course": "kathak"})
dm(IG, "hi")
assert AI_TURNS == ["hi"] and follow_up_due(IG), "a commenter keeps follow-ups"

# ── 3. needs a person: one line, team told, muted, no follow-ups ─────────────
fresh(IG, lead_name="Asha (@asha.k)")
dm(IG, "when do we get utsav photos")
assert SENT == [LINE] and not AI_TURNS and muted(IG) and follow_up_due(IG) is None, (SENT, AI_TURNS)
for part in ("Instagram: Asha (@asha.k)", "Message: when do we get utsav photos", "https://ig.me/m/asha.k"):
    assert part in ALERTS[0], ALERTS
fresh(IG)
dm(IG, "mujhe call karo")
assert SENT == [LINE_HINGLISH] and len(ALERTS) == 1, SENT

# ── 4. promo / emoji: nothing at all ─────────────────────────────────────────
fresh(IG)
dm(IG, "please check my page")
assert not (AI_TURNS or SENT or ALERTS) and not muted(IG) and follow_up_due(IG) is None
for emoji in ("🔥🔥", "❤️", "..."):
    fresh(IG)
    dm(IG, emoji)
    assert not (AI_TURNS or SENT or ALERTS or MODEL_CALLS), (emoji, AI_TURNS, MODEL_CALLS)
fresh(IG, course="kathak", history=ASKED)  # one 👍 in a course chat may be an answer; a second is a loop
dm(IG, "👍")
assert AI_TURNS == ["👍"] and len(MODEL_CALLS) == 1
dm(IG, "👍")
assert not (AI_TURNS or MODEL_CALLS), "second emoji in a row"

# ── 5. cases that need no model ──────────────────────────────────────────────
for text, referral in (("98765 43210", None), ("please check my page", {"ad_id": "1"})):
    fresh(IG)
    dm(IG, text, referral)
    assert AI_TURNS == [text] and not MODEL_CALLS and not ALERTS, (text, MODEL_CALLS)

# ── 6. muted chat: no reply, the team hears at most hourly ───────────────────
fresh(IG)
cs.mark_escalated(IG)
dm(IG, "what are the fees?")
assert not (SENT or AI_TURNS) and len(ALERTS) == 1 and "muted" in ALERTS[0], ALERTS
dm(IG, "what are the fees?")
assert not ALERTS, "once an hour"
dm(IG, "my number is 9876543210")
assert len(ALERTS) == 1 and "+919876543210" in ALERTS[0], "a phone number always gets through"
KV.pop(f"meta_muted_alert:{IG}")
dm(IG, "please check my page")
assert not (ALERTS or SENT), "promos in a muted chat are not reported"

# ── 7. paid and QR-sent people reach the team, not the support-numbers block ─
for state, note in (({"payment_status": "PAID", "stage": "ENROLLED"}, "PAID"), ({"qr_code_sent": True}, "QR")):
    fresh(IG, course="kathak", history=ASKED, **state)
    dm(IG, "when do we get utsav photos")
    assert SENT == [LINE] and len(ALERTS) == 1 and muted(IG), (note, SENT, ALERTS)
    assert ic._DM_STAGE_NOTES["paid" if note == "PAID" else "qr_pending"] in MODEL_CALLS[0], note
fresh(IG, payment_status="PAID", stage="ENROLLED")  # the handoff itself (explicit "agent", complaints)
assert asyncio.run(ah.execute_agent_handoff_async(IG, user_reply_text="ok", escalation_reason="Complaint",
                                                  send_connecting_notice=False)) is True
assert SENT == ["ok"] and "Why: Complaint" in ALERTS[0] and muted(IG), (SENT, ALERTS)

# ── 8. the team could not be told: no promise, AI stays on, numbers once ─────
for configured in (True, False):
    fresh(IG)
    TELEGRAM_UP[0] = False
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    if not configured:
        os.environ["TELEGRAM_BOT_TOKEN"], TELEGRAM_UP[0] = "", True
    dm(IG, "when do we get utsav photos")
    assert len(SENT) == 1 and SENT[0] != LINE and "+91" in SENT[0] and not muted(IG), (configured, SENT)
    dm(IG, "when do we get utsav photos")
    assert not SENT and not muted(IG), "support numbers once an hour"
    os.environ["TELEGRAM_BOT_TOKEN"] = token


class _Broken(_Telegram):
    async def post(self, url, json=None): raise RuntimeError(f"cannot reach {url}")


agent_summary.httpx, printed = SimpleNamespace(AsyncClient=_Broken), io.StringIO()
fresh(IG)
with contextlib.redirect_stdout(printed):
    assert asyncio.run(agent_summary.alert_team_async(IG, "check", "hello")) is False
assert "secret-token" not in printed.getvalue(), "the bot token must never reach the logs"
agent_summary.httpx = SimpleNamespace(AsyncClient=_Telegram)

# ── 9. model down: behaves as before ─────────────────────────────────────────
fresh(IG)
MODEL_UP[0] = False
dm(IG, "please check my page")
assert AI_TURNS == ["please check my page"] and not ALERTS and not muted(IG)

# ── 10. always on: the video editor's pitch (ig_seriouss, 17 Dec) gets no reply and no follow-ups ──
# The AI is switched off from the CRM side, the team is told, and nothing in the environment can turn the gate off.
for setting in ("off", "log", ""):
    os.environ["META_INTENT_GATE"] = setting
    fresh(IG)
    dm(IG, PITCH)
    assert not (AI_TURNS or SENT) and cs.is_ai_killed(IG) and muted(IG) and follow_up_due(IG) is None, (setting, AI_TURNS, SENT)
    assert len(ALERTS) == 1 and "clear spam" in ALERTS[0], ALERTS
    dm(IG, "what are the fees?")  # even a later real question: only the CRM can resume it
    assert not (AI_TURNS or SENT or MODEL_CALLS), (setting, AI_TURNS, SENT)
fresh(IG, course="kathak")  # a lead who has asked about a course survives one pitch line
dm(IG, "what are the fees?")
dm(IG, PITCH)
assert not cs.is_ai_killed(IG) and not muted(IG), "a lead who engaged is not switched off for one pitch"

# ── 11. WhatsApp is untouched ────────────────────────────────────────────────
for text in ("please check my page", PITCH, "when do we get utsav photos", "hi", "🔥"):
    fresh(WA, is_target_ad=True)  # WhatsApp answers ad leads only
    dm(WA, text)
    assert AI_TURNS == [text] and not (ALERTS or MODEL_CALLS or SENT), (text, ALERTS, MODEL_CALLS)
fresh(WA, is_target_ad=True)
cs.mark_escalated(WA)
dm(WA, "what are the fees?")
assert not (ALERTS or MODEL_CALLS or SENT or AI_TURNS)
fresh(WA, is_target_ad=True, qr_code_sent=True)  # a QR-sent WhatsApp lead still gets the support numbers and keeps the AI
dm(WA, "agent")
assert len(SENT) == 1 and "+91" in SENT[0] and not ALERTS and not muted(WA), SENT
fresh(WA, is_target_ad=True)
dm(WA, "agent")
assert SENT and "Connecting you" in SENT[0] and not ALERTS and muted(WA), SENT
fresh(IG)
TELEGRAM_UP[0] = False
assert asyncio.run(ah.assign_lead_to_available_agent_async(IG)) is None, "silent-lead handoff needs the alert too"
TELEGRAM_UP[0] = True
assert asyncio.run(ah.assign_lead_to_available_agent_async(IG)) and "No reply to our follow-ups" in ALERTS[-1]
ALERTS.clear()
assert asyncio.run(ah.assign_lead_to_available_agent_async(WA)) and not ALERTS

# ── 12. a 1-on-1 request stops the bot: the team hears about it on IG/FB only ─
async def _one_on_one(user_message, session_state, conversation_history, course_id=None):
    return {"reply": "numbers", "followup": None, "buttons": [],
            "new_state": dict(session_state, _last_turn={"wants_one_on_one": True})}


ch.handle_incoming_message = _one_on_one
for phone, alerts in ((IG, 1), (WA, 0)):
    fresh(phone, course="kathak")
    asyncio.run(ch._handle_conversation_turn_unlocked(phone, "1-1 class milegi?", []))
    assert len(ALERTS) == alerts, (phone, ALERTS)

async def _refund(user_message, session_state, conversation_history, course_id=None):
    return {"reply": "AI reply", "followup": None, "buttons": [],
            "new_state": dict(session_state, _last_turn={"is_complaint_or_refund": True})}


async def _risk(text, history=None, state=None):
    return {"resolution_type": "ESCALATE_TO_AGENT", "reply_message": "x", "has_risk_or_legal": True}


ch.handle_incoming_message, ch.evaluate_refusal_async = _refund, _risk
fresh(IG, course="kathak", payment_status="PAID", stage="ENROLLED")  # a paid student's refund demand
asyncio.run(ch._handle_conversation_turn_unlocked(IG, "refund my money", []))
assert len(ALERTS) == 1 and len(SENT) == 1 and "team member" in SENT[0] and muted(IG), (SENT, ALERTS)
fresh(WA, course="kathak", payment_status="PAID", stage="ENROLLED")
asyncio.run(ch._handle_conversation_turn_unlocked(WA, "refund my money", []))
assert not ALERTS and len(SENT) == 1 and "+91" in SENT[0] and not muted(WA), (SENT, ALERTS)

# ── 13. complaint comments: no public reply, the team is told ────────────────
replies, verdict = [], {}


async def _evaluate(*a, **k): return dict(verdict)
async def _reply(comment_id, message, channel=None): replies.append(message); return {"id": "ok"}


meta_routes.evaluate_and_generate_comment_actions_async, meta_routes.reply_to_comment_async = _evaluate, _reply
meta_routes.get_random_delay = lambda: 0
for intent, alerts in (("COMPLAINT", 1), ("SPAM_OR_IRRELEVANT", 0)):
    reset()
    verdict.update(should_reply=False, intent=intent)
    asyncio.run(meta_routes._handle_comment_async({}, "c1", "55", "ravi", "p1", "never joining again", "instagram"))
    assert len(ALERTS) == alerts and not replies, (intent, ALERTS)
    assert not alerts or ("@ravi" in ALERTS[0] and "never joining again" in ALERTS[0]), ALERTS


class _Webhook:
    async def json(self):
        return {"object": "instagram", "entry": [{"id": "PAGE", "changes": [{"field": "comments", "value": {
            "id": "c2", "text": "this is a scam, refund my money", "from": {"id": "56", "username": "meena"},
            "media": {"id": "p1"}}}]}]}


async def _complaint_webhook():  # the keyword filter in the webhook skips these before the AI ever sees them
    from fastapi import BackgroundTasks
    background = BackgroundTasks()
    await meta_routes.receive_meta_webhook(_Webhook(), background)
    await background()


reset()
os.environ["META_LOG_ONLY"] = ""
meta_routes.get_post_config = lambda post_id: {"course": "all"}
asyncio.run(_complaint_webhook())
assert len(ALERTS) == 1 and "@meena" in ALERTS[0] and not replies, ALERTS

# ── 14. real course enquiries are never switched off, muted or left without a reply ──
# The fake model answers "course" unless told otherwise: this proves what the CODE does with each label. Whether the real
# model gives a real enquiry the label "course" is scripts/eval_meta_intent.py (real model, costs a few cents).
INTENTS.update({"Can I follow you for updates about new batches?": ("spam", "English"),   # the model's worst mistakes
                "Is your page verified? I want to be sure before paying": ("spam", "English"),
                "Superb reel mam, loved the costumes": ("ignore", "English"),
                "asdkjh qwe": ("ignore", "English")})
fresh(IG)  # a normal chat: hello, then questions, answers, a payment ask. Every message is answered.
for step, text in enumerate(("hi", "Yoga ki fees kitni hai?", "ok", "7 baje wala", "9876543210", "Payment link bhej do")):
    dm(IG, text)
    assert AI_TURNS == [text] and not ALERTS and not muted(IG) and not cs.is_ai_killed(IG), (text, AI_TURNS, ALERTS)
    assert step == 0 or follow_up_due(IG), (text, "follow-ups must keep running for a course lead")
fresh(IG)  # the model mislabels some of a real lead's messages: they get silence at worst, never the kill
dm(IG, "Kathak classes ki fees kitni hai aur timing kya hai?")
for wrong in ("Can I follow you for updates about new batches?", "Is your page verified? I want to be sure before paying"):
    dm(IG, wrong)
    assert not AI_TURNS and not muted(IG) and not cs.is_ai_killed(IG), (wrong, "one wrong label must not switch a lead off")
    dm(IG, "Is there a free demo class?")  # the next real question is answered again
    assert AI_TURNS == ["Is there a free demo class?"] and follow_up_due(IG) and not cs.is_ai_killed(IG), AI_TURNS
for wrong in ("asdkjh qwe", "Superb reel mam, loved the costumes") * 2:  # four non-course messages in a row: still alive
    dm(IG, wrong)
assert not cs.is_ai_killed(IG), "4 in a row is below the limit"
dm(IG, "Fees kitni hai?")
assert AI_TURNS == ["Fees kitni hai?"] and not cs.is_ai_killed(IG), "a real question resets the run"
for text in (PITCH, "Follow my page 🙏", "🔥"):  # an ad click is always a course enquiry: the model is not even asked
    fresh(IG)
    dm(IG, text, {"ad_id": "1"})
    assert AI_TURNS == [text] and not MODEL_CALLS and not cs.is_ai_killed(IG) and not muted(IG), (text, MODEL_CALLS)
fresh(IG)  # the model is down: the AI answers as before, nobody is switched off
MODEL_UP[0] = False
for text in ("Kathak classes ki fees kitni hai?", "Please follow my page", PITCH):
    dm(IG, text)
    assert AI_TURNS == [text] and not cs.is_ai_killed(IG) and not muted(IG), (text, AI_TURNS)
for state in ({"payment_status": "PAID", "stage": "ENROLLED"}, {"qr_code_sent": True}):  # paid / QR-sent: never switched off
    fresh(IG, course="kathak", **state)
    for _ in range(6):
        dm(IG, "Can I follow you for updates about new batches?")
    assert not cs.is_ai_killed(IG), state

print("OK: IG/FB sales replies only for course enquiries; the team is told before anyone is promised a reply; "
      "paid and QR-sent people reach the team; muted chats and complaint comments are reported; WhatsApp unchanged; "
      "real course leads are answered, kept on follow-ups and never switched off by a wrong label")
