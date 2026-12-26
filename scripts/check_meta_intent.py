"""Self-check: unified spam gate (WA/IG/FB) with zero Telegram.
- IG/FB: classify_dm_async (lowercased), 2x explicit spam kills, 5x noise kills, 1 ignore + 1 spam safe,
  ad_click skips LLM without marking dm_engaged, greeting leaves streaks unchanged, team hands off without Telegram,
  paid/QR leads protected, silent_timeout resumes on anything but clear spam and promotes repeat spammers to kill_ai.
- Silence needs proof (chat_state.stays_silent), all channels: a lead's unclear message is answered and followed up,
  only clear spam and a stranger's unclear message are not; five unclear ones in a row still switch the AI off.
- WhatsApp: a stranger's emoji is skipped free (kills at 5, zero LLM call), keeps follow-ups on 'hi', keeps 'team' on KB/RAG path,
  clear spam from the existing extractor skips the reply LLM and kills via update_spam_state,
  silent_timeout stays muted so AI never talks over Interakt agents.
- State hygiene: kill_reason survives Redis hash loss, _iso_to_epoch matches Redis int epoch,
  mark_escalated overwrites stale silent_timeout, single-write kill_ai/resume_ai, TTL missing-column cache.
Offline: fake model, sender, chat history and Redis; Supabase is switched off.
Run: python scripts/check_meta_intent.py
"""
import asyncio
import json
import os
import sys
import time
from types import SimpleNamespace

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

for _key in ("SUPABASE_URL", "SUPABASE_KEY", "REDIS_URL", "UPSTASH_REDIS_REST_URL", "UPSTASH_REDIS_REST_TOKEN",
             "OPENROUTER_API_KEY"):
    os.environ[_key] = ""
os.environ["OPENAI_API_KEY"] = "offline-check"

from src.api import meta_routes
from src.core import conversation_handler as ch, intent_classifier as ic, lead_logger
from src.services import agent_handoff as ah, meta_client, redis_client
from src.state import chat_history, chat_state as cs
from src.workers import tasks

assert cs.supabase is None and chat_history.supabase is None, "the check must never reach the live database"

SENT, AI_TURNS, MODEL_CALLS, HISTORY, KV, ASSIGNED_WA = [], [], [], {}, {}, []
MODEL_UP = [True]


class _Redis:
    def get(self, k): return KV.get(k)
    def set(self, k, v, *a, **kw): KV[k] = v; return True
    def setex(self, k, ttl, v): KV[k] = v; return True
    def mget(self, keys): return [KV.get(k) for k in keys]
    def delete(self, *keys): [KV.pop(k, None) for k in keys]
    def hset(self, k, f, v): KV.setdefault(k, {})[f] = v; return 1
    def hdel(self, k, f): KV.get(k, {}).pop(f, None)
    def hexists(self, k, f): return f in KV.get(k, {})
    def hgetall(self, k): return dict(KV.get(k, {}))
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
INTENTS = {
    PITCH: ("spam", "English"),
    "what are the fees?": ("course", "English"),
    "hi": ("greeting", "English"),
    "when do we get utsav photos": ("team", "English"),
    "mujhe call karo": ("team", "Hinglish"),
    "please check my page": ("ignore", "English"),
    "Can I follow you for updates about new batches?": ("spam", "English"),
    "Is your page verified? I want to be sure before paying": ("spam", "English"),
    "Superb reel mam, loved the costumes": ("ignore", "English"),
    "asdkjh qwe": ("ignore", "English"),
    "👍": ("ignore", "English"),
    "UPPER_SPAM": (" Spam ", "English"),
}


class _Model:
    async def ainvoke(self, messages):
        context = messages[1].content
        MODEL_CALLS.append(context)
        if not MODEL_UP[0]:
            raise RuntimeError("AI down")
        intent, language = INTENTS.get(context.split("LATEST message:\n", 1)[1], ("course", "English"))
        return SimpleNamespace(content=json.dumps({"intent": intent, "language": language}))


async def _send(phone, msg, *a, **k): SENT.append(msg); return True
async def _save_message(phone, role, text, *a, **k): HISTORY.setdefault(phone, []).append({"role": role, "content": text})
async def _history(phone, *a, **k): return [dict(t) for t in HISTORY.get(phone, [])]
async def _noop(*a, **k): return None
async def _assign(phone, agent): return ah.NOT_INTERAKT_CHANNEL if phone.startswith(("ig_", "fb_")) else ah.ASSIGNED
async def _track_assign(phone, agent): ASSIGNED_WA.append((phone, agent)); return True


async def _ai_reply(phone, text, history, start_time=None, referral=None):
    AI_TURNS.append(text)
    await _save_message(phone, "assistant", "AI reply")
    state = await cs.get_user_state_async(phone)
    cs.arm_followup_timer(state, topic="check")
    await cs.save_user_state_async(phone, state)


cs.redis_conn = chat_history.redis_conn = ah.redis_conn = _Redis()
redis_client.get_async_redis_connection = tasks.get_async_redis_connection = lambda: _AsyncRedis()
ic._get_classifier_llm = lambda: _Model()
tasks.get_recent_history_async = _history
tasks.save_message_async = ah.save_message_async = ch.save_message_async = _save_message
tasks.send_text_message_async = ah.send_text_message_async = ch.send_text_message_async = _send
tasks.log_message_async = ah.log_message_async = ch.log_message_async = _noop
tasks.assign_chat_to_agent_async = _track_assign
ah.assign_chat_to_agent_detailed_async = _assign
tasks.handle_ai_reply_async = _ai_reply
tasks.log_lead_action = lead_logger.log_lead_action = lambda *a, **k: None
meta_client.get_lead_name_async = _noop


def reset():
    for box in (SENT, AI_TURNS, MODEL_CALLS, HISTORY, KV, cs._memory_sessions, ASSIGNED_WA):
        box.clear()
    MODEL_UP[0] = True


def fresh(phone, history=None, **state):
    reset()
    if history:
        HISTORY[phone] = list(history)
    cs.save_user_state(phone, {**cs.get_user_state(phone), **state})


def dm(phone, text, referral=None):
    for box in (SENT, AI_TURNS, MODEL_CALLS, ASSIGNED_WA):
        box.clear()
    asyncio.run(tasks._execute_pipeline_async(phone, text, referral or {}))


def muted(phone): return bool(cs.is_escalated(phone))
def follow_up_due(phone): return cs.get_user_state(phone).get("next_followup_due_at")


LINE, LINE_HINGLISH = tasks._TEAM_WILL_REPLY["english"], tasks._TEAM_WILL_REPLY["hinglish"]
IG, WA = "ig_100", "919999000111"
ASKED = [{"role": "user", "content": "x"}, {"role": "assistant", "content": "y"}]

# ── 1. IG/FB course enquiry ──────────────────────────────────────────────────
fresh(IG)
dm(IG, "what are the fees?")
assert AI_TURNS == ["what are the fees?"] and not muted(IG) and follow_up_due(IG)

# ── 2. IG/FB stranger's "hi": a reply each time, no follow-ups ───────────────
fresh(IG)
for _ in range(2):
    dm(IG, "hi")
    assert AI_TURNS == ["hi"] and not muted(IG) and follow_up_due(IG) is None
fresh(IG, course="kathak", history=ASKED)
dm(IG, "hi")
assert AI_TURNS == ["hi"] and follow_up_due(IG)
fresh(IG)
KV[f"meta_commenter:{IG}"] = json.dumps({"course": "kathak"})
dm(IG, "hi")
assert AI_TURNS == ["hi"] and follow_up_due(IG)

# ── 3. IG/FB needs a person (works WITHOUT Telegram) ─────────────────────────
fresh(IG, lead_name="Asha (@asha.k)")
dm(IG, "when do we get utsav photos")
assert SENT == [LINE] and not AI_TURNS and muted(IG) and follow_up_due(IG) is None, (SENT, AI_TURNS)
fresh(IG)
dm(IG, "mujhe call karo")
assert SENT == [LINE_HINGLISH] and muted(IG)
fresh(IG, course="kathak", history=ASKED, payment_status="PAID", stage="ENROLLED")
dm(IG, "when do we get utsav photos")
assert SENT == [LINE] and muted(IG) and ic._DM_STAGE_NOTES["paid"] in MODEL_CALLS[0]
assert asyncio.run(ah.assign_lead_to_available_agent_async(IG)) is not None, "IG/FB handoff must not depend on Telegram"

# ── 4. IG/FB promo / emoji / uppercase intent ────────────────────────────────
fresh(IG)
dm(IG, "please check my page")
assert not (AI_TURNS or SENT) and not muted(IG) and cs.get_user_state(IG)["ignored_streak"] == 1
for emoji in ("🔥🔥", "❤️", "..."):
    fresh(IG)
    dm(IG, emoji)
    assert not (AI_TURNS or SENT or MODEL_CALLS), emoji
# A lead's unclear messages are answered and followed up; the fifth in a row switches the AI off.
fresh(IG, course="kathak", history=ASKED)
for count in range(1, 5):
    dm(IG, "👍")
    assert AI_TURNS == ["👍"] and follow_up_due(IG) and cs.get_user_state(IG)["ignored_streak"] == count
dm(IG, "👍")
assert cs.is_ai_killed(IG) and not AI_TURNS

# Uppercase/padded intent label is normalized before checking DM_INTENTS.
fresh(IG)
dm(IG, "UPPER_SPAM")
assert not cs.is_ai_killed(IG) and cs.get_user_state(IG)["spam_streak"] == 1
dm(IG, "UPPER_SPAM")
assert cs.is_ai_killed(IG) and not AI_TURNS

# ── 5. Ad clicks skip LLM without setting dm_engaged; 2x spam kills ──────────
fresh(IG)
dm(IG, PITCH, {"ad_id": "1"})
assert AI_TURNS == [PITCH] and not MODEL_CALLS and not cs.get_user_state(IG).get("dm_engaged")
dm(IG, PITCH)
assert not cs.is_ai_killed(IG) and not AI_TURNS and cs.get_user_state(IG)["spam_streak"] == 1
dm(IG, PITCH)
assert cs.is_ai_killed(IG) and not AI_TURNS
# Someone who came from an ad is a lead, also before naming a course: an unclear answer gets a reply.
fresh(IG)
dm(IG, "hi", {"ad_id": "1"})
dm(IG, "asdkjh qwe")
assert AI_TURNS == ["asdkjh qwe"] and follow_up_due(IG)

# Engaged lead survives one mislabeled spam line.
fresh(IG)
dm(IG, "what are the fees?")
dm(IG, "Can I follow you for updates about new batches?")
assert not cs.is_ai_killed(IG) and not muted(IG)

# ── 6. Silent timeout: IG/FB resumes on anything but clear spam (1 LLM call) & promotes spam; WA stays muted ─
for back in ("what are the fees?", "asdkjh qwe", "hi"):
    fresh(IG, course="kathak")
    cs.mark_escalated(IG, reason=cs.SILENT_TIMEOUT_REASON)
    dm(IG, PITCH)
    assert not AI_TURNS and muted(IG) and len(MODEL_CALLS) == 1 and cs.get_user_state(IG)["ignored_streak"] == 1
    dm(IG, back)
    assert AI_TURNS == [back] and not muted(IG) and len(MODEL_CALLS) == 1, back
fresh(IG, course="kathak")
cs.mark_escalated(IG, reason=cs.SILENT_TIMEOUT_REASON)
dm(IG, "mujhe call karo")
assert SENT == [LINE_HINGLISH] and muted(IG), "asking for a person after going quiet must not meet silence"
fresh(IG, course="kathak")
cs.mark_escalated(IG, reason=cs.SILENT_TIMEOUT_REASON)
for _ in range(5):
    dm(IG, "please check my page")
assert cs.is_ai_killed(IG) and not AI_TURNS
# Manual / standby escalation overwrites stale silent_timeout.
fresh(IG, course="kathak")
cs.mark_escalated(IG, reason=cs.SILENT_TIMEOUT_REASON)
cs.mark_escalated(IG)
assert cs.get_user_state(IG)["escalation_reason"] == "manual"
dm(IG, "what are the fees?")
assert not AI_TURNS and muted(IG)
# WhatsApp silent_timeout stays muted so AI never talks over Interakt sales agents.
fresh(WA, is_target_ad=True, course="yoga")
cs.mark_escalated(WA, reason=cs.SILENT_TIMEOUT_REASON)
dm(WA, "what are the fees?")
assert not AI_TURNS and muted(WA) and not MODEL_CALLS

# ── 7. WhatsApp: zero classify_dm_async calls, free emoji skip, keeps 'hi' & 'team' ─
fresh(WA, is_target_ad=True)
dm(WA, "🔥")
assert not (AI_TURNS or SENT or MODEL_CALLS or ASSIGNED_WA) and cs.get_user_state(WA)["ignored_streak"] == 1
fresh(WA, is_target_ad=True)
dm(WA, "hi")
assert AI_TURNS == ["hi"] and not MODEL_CALLS and follow_up_due(WA)
dm(WA, "when do we get utsav photos")
assert AI_TURNS == ["when do we get utsav photos"] and not MODEL_CALLS and not muted(WA)
fresh(WA, is_target_ad=True)
for _ in range(4):
    dm(WA, "🔥")
    assert not cs.is_ai_killed(WA)
dm(WA, "🔥")
assert cs.is_ai_killed(WA) and not ASSIGNED_WA
fresh(WA, is_target_ad=True, course="yoga", history=[{"role": "user", "content": "🔥"}, {"role": "assistant", "content": "y"}])
dm(WA, "👍")
assert AI_TURNS == ["👍"], "a lead's emoji reaches the AI, also right after another one"

# ── 8. WhatsApp spam_signal inside existing extractor (0 extra LLM calls) ────
orig_extract = ic.extract_intent_and_state_changes


async def _fake_wa_extract(text, state=None, history=None):
    return {**ic._empty_flags(), "spam_signal": "ignore" if "alzzzo" in text.lower() else "spam" if "edit your videos" in text.lower() else "none"}


PROMPTS = []
orig_reply_llm = ch._get_reply_llm
class _FakeReplyLLM:
    async def ainvoke(self, messages):
        PROMPTS.append(messages[-1].content)
        return SimpleNamespace(content=json.dumps({"reply": "Thanks, checking your payment!", "followup": "null"}))
ch._get_reply_llm = lambda: _FakeReplyLLM()
ic.extract_intent_and_state_changes = _fake_wa_extract
fresh(WA, is_target_ad=True)
asyncio.run(ch._handle_conversation_turn_unlocked(WA, "fees kitni hai", []))
assert "hard to read" not in PROMPTS[-1]
for count in range(1, 5):  # unclear: answered (told to work out the meaning), followed up, and still counted
    SENT.clear()
    res = asyncio.run(ch._handle_conversation_turn_unlocked(WA, "alzzzo", []))
    assert res["status"] == "answered" and "hard to read" in PROMPTS[-1], res
    assert SENT == ["Thanks, checking your payment!"], SENT  # and never the word "null" as a second message
    assert follow_up_due(WA) and cs.get_user_state(WA)["ignored_streak"] == count
SENT.clear()
res = asyncio.run(ch._handle_conversation_turn_unlocked(WA, "alzzzo", []))
assert res["status"] == "spam_killed" and cs.is_ai_killed(WA) and not SENT, res
fresh(WA, is_target_ad=True)
res_sp1 = asyncio.run(ch._handle_conversation_turn_unlocked(WA, "I can edit your videos", []))
assert res_sp1["status"] == "spam_ignored" and not SENT and not cs.is_ai_killed(WA) and cs.get_user_state(WA)["spam_streak"] == 1
res_sp2 = asyncio.run(ch._handle_conversation_turn_unlocked(WA, "I can edit your videos", []))
assert res_sp2["status"] == "spam_killed" and cs.is_ai_killed(WA)

# Paid / QR-sent leads sending ANY [MEDIA:...] (incl. promo-captioned payment receipts) bypass spam completely.
RECEIPT = "[MEDIA:image]\nHaven't tried super.money yet? Get flat ₹21 https://link.super.money/x"
async def _spam_labeled_extract(text, state=None, history=None):
    return {**ic._empty_flags(), "spam_signal": "spam"}
ic.extract_intent_and_state_changes = _spam_labeled_extract
for protected_state in ({"qr_code_sent": True}, {"is_qr_sent": True}, {"payment_status": "PAID"}):
    fresh(IG, **protected_state)
    dm(IG, RECEIPT)
    assert AI_TURNS == [RECEIPT] and not MODEL_CALLS and not cs.get_user_state(IG).get("ignored_streak"), (protected_state, AI_TURNS, MODEL_CALLS)
    for text in (RECEIPT, "wet place"):  # typed text too: one wrong label must not cost a payment
        res_p = asyncio.run(ch.handle_incoming_message(text, {"phone": WA, **protected_state}, []))
        assert res_p["reply"] and "spam_signal" not in res_p, (protected_state, text, res_p)
    res_wa_gate = asyncio.run(tasks._handle_whatsapp_fast_gate(WA, RECEIPT, [], dict(protected_state), False))
    assert res_wa_gate is None, (protected_state, res_wa_gate)
ch._get_reply_llm = orig_reply_llm
ic.extract_intent_and_state_changes = orig_extract

# ── 9. kill_reason persists without Redis hash; _iso_to_epoch; TTL missing-col cache ─
fresh(IG)
cs.kill_ai(IG, "auto: spam")
KV.pop(cs.AI_KILL_KEY, None)
assert cs.is_ai_killed(IG)
dm(IG, "what are the fees?")
assert not (AI_TURNS or SENT or MODEL_CALLS)
assert cs._iso_to_epoch("2026-12-21T05:10:00Z") == 1797829800
assert cs._iso_to_epoch("bad") is None
cs._missing_state_columns["kill_reason"] = time.time() - cs._MISSING_COL_RETRY_SEC - 1
assert cs._is_col_skipped("kill_reason") is False

# ── 10. Complaint comment stays suppressed without Telegram ──────────────────
replies = []
async def _eval_c(*a, **k): return {"should_reply": False, "intent": "COMPLAINT"}
async def _reply_c(comment_id, message, channel=None): replies.append(message); return {"id": "ok"}
meta_routes.evaluate_and_generate_comment_actions_async, meta_routes.reply_to_comment_async = _eval_c, _reply_c
meta_routes.get_random_delay = lambda: 0
asyncio.run(meta_routes._handle_comment_async({}, "c1", "55", "ravi", "p1", "refund please", "instagram"))
assert not replies

# ── 11. Model down: fails open ───────────────────────────────────────────────
fresh(IG)
MODEL_UP[0] = False
dm(IG, "please check my page")
assert AI_TURNS == ["please check my page"] and not muted(IG)

print("OK: Telegram removed; IG/FB + WA share one silence rule and one counter: a lead's unclear message is answered, only clear "
      "spam and strangers' noise are not; silent_timeout safe across channels; state hygiene verified")
