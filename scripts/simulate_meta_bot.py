"""Simulator: the REAL Instagram / Facebook bot (gate -> extractor -> reply -> state -> follow-up sweeper) talking to a
stand-in for gpt-4o-mini. Nothing is sent, no API / Supabase / Redis is reached.

What is real:   every line of src/ that runs between "a DM arrives" and "the bot has answered or stayed silent".
What is faked:  only the model. `Gpt4oMini` is a drop-in for ChatOpenAI(model="gpt-4o-mini"): the same `ainvoke(messages)`
                call, the same messages (the real prompts), an AIMessage back with the same fields, and gpt-4o-mini's
                formatting accidents (```json fences, timeouts, 429s, empty / cut-off output).
What is NOT proven: which LABEL the real model gives a message. Each turn below states the label it assumes (`intent=`),
                written by reading the classifier prompt. A wrong assumption is a wrong test: check the ones you doubt
                with scripts/eval_meta_intent.py (real model, costs cents). This file proves what the BOT does with a label.

Run:  venv/Scripts/python.exe scripts/simulate_meta_bot.py          (prints every conversation, exits 1 on a mismatch)
      venv/Scripts/python.exe scripts/simulate_meta_bot.py -q       (only the summary)
      venv/Scripts/python.exe scripts/simulate_meta_bot.py --1000   (scripts/dm_cases.py: 1000 DMs, first message + mid-chat; slow)
      venv/Scripts/python.exe scripts/simulate_meta_bot.py --media  (photos / voice notes / videos: what reaches the bot)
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
QUIET = "-q" in sys.argv

# Before any src import: .env points at the live database. load_dotenv never overrides what is already set.
for _key in ("SUPABASE_URL", "SUPABASE_KEY", "REDIS_URL", "UPSTASH_REDIS_REST_URL", "UPSTASH_REDIS_REST_TOKEN",
             "OPENROUTER_API_KEY", "HR_PHONE", "TEST_MODE", "ALLOWED_TEST_NUMBERS"):  # TEST_MODE: welcomes every course-less DM
    os.environ[_key] = ""
os.environ["OPENAI_API_KEY"] = "offline-check"
for _p in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):  # a dead proxy: any stray HTTP call fails instead of costing money
    os.environ[_p] = "http://127.0.0.1:9"

UNSCRIPTED = []  # model calls the simulator has no answer for: the bot made a call this file does not know about


class _Trap:
    """Any ChatOpenAI the bot builds on its own (refusal engine, translator, contextual follow-up...) lands here."""
    def __init__(self, *a, **k): pass

    async def ainvoke(self, messages, *a, **k):
        UNSCRIPTED.append(str(messages[0].content)[:70].replace("\n", " "))
        raise RuntimeError("gpt-4o-mini simulator: no script for this call")


import langchain_openai  # noqa: E402
langchain_openai.ChatOpenAI = _Trap  # before src is imported, so every `from langchain_openai import ChatOpenAI` gets it
from langchain_core.messages import AIMessage  # noqa: E402

from src.api import meta_routes  # noqa: E402,F401
from src.core import conversation_handler as ch, intent_classifier as ic, lead_logger  # noqa: E402
from src.services import agent_handoff as ah, agent_summary, interakt, meta_client, redis_client  # noqa: E402
from src.state import chat_history, chat_state as cs  # noqa: E402
from src.workers import tasks  # noqa: E402

assert cs.supabase is None and chat_history.supabase is None, "the simulator must never reach the live database"
# The follow-up worker builds a Supabase client when imported (no network call). Give it a dummy address just for that,
# then replace the client below.
os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"] = "https://offline.invalid", "offline"
from src.workers import whatsapp_followup_worker as worker  # noqa: E402
os.environ["SUPABASE_URL"] = os.environ["SUPABASE_KEY"] = ""

# ── the stand-in for gpt-4o-mini ─────────────────────────────────────────────────────────────────────
BOT_REPLY = {  # what the reply model writes when a turn does not script it: wording is not under test
    "English": "Sure! Which course would you like to join: Yoga, Kathak or Dance? 😊",
    "Hinglish": "Ji bilkul! Aap kaunsa course seekhna chahte hain: Yoga, Kathak ya Dance? 😊",
}


class Gpt4oMini:
    """ChatOpenAI(model="gpt-4o-mini") for the three jobs the bot gives it. `role` says which getter returned it."""
    turn = None   # the customer message being processed, with the verdict the model gives it
    calls = []    # ("dm" | "extract" | "reply", ...) of the current message

    def __init__(self, role):
        self.role = role

    async def ainvoke(self, messages, *a, **k):
        system, last = str(messages[0].content), str(messages[-1].content)
        turn = Gpt4oMini.turn
        if self.role == "reply":
            kind, seen = "reply", last
        elif system == ic._DM_INTENT_PROMPT:
            kind, seen = "dm", last.split("LATEST message:\n", 1)[1]
        elif system in (ic.EXTRACTOR_SYSTEM_PROMPT, ic.EXTRACTOR_SYSTEM_PROMPT_COMPACT):
            kind, seen = "extract", last.rsplit("LATEST CUSTOMER MESSAGE:\n", 1)[1]
        else:
            UNSCRIPTED.append(system[:70].replace("\n", " "))
            raise RuntimeError("gpt-4o-mini simulator: no script for this call")
        assert turn["text"][:1500].strip() in seen, f"the model was shown a different message: {seen[:80]!r}"
        Gpt4oMini.calls.append(kind)
        language = turn["lang"]
        if kind == "dm":
            quirk = turn.get("quirk")
            if quirk == "timeout":
                raise TimeoutError("Request timed out.")
            if quirk == "ratelimit":
                raise RuntimeError("Error code: 429 - {'error': {'code': 'rate_limit_exceeded'}}")
            label = {"upper": turn["intent"].capitalize(), "other_label": "pitch"}.get(quirk, turn["intent"])
            body = json.dumps({"intent": label, "language": language})
            body = {"fenced": f"```json\n{body}\n```", "empty": "", "truncated": body[:22],
                    "prose": f"Sure! Here is the JSON:\n{body}"}.get(quirk, body)
        elif kind == "extract":
            flags = {"customer_intent": "QUESTION", "detected_language": language, "wants_hr": turn["intent"] == "hr",
                     **turn.get("flags", {})}
            body = json.dumps(flags)
        else:
            body = json.dumps({"reply": turn.get("reply") or BOT_REPLY.get(language, BOT_REPLY["English"]),
                               "followup": None, "buttons": []})
        return AIMessage(content=body, response_metadata={"model_name": "gpt-4o-mini-2024-07-18", "finish_reason": "stop"},
                         usage_metadata={"input_tokens": len(system + last) // 4, "output_tokens": len(body) // 4,
                                         "total_tokens": (len(system + last) + len(body)) // 4})


CLASSIFIER, REPLY = Gpt4oMini("classifier"), Gpt4oMini("reply")
ic._get_classifier_llm = lambda: CLASSIFIER
ch._get_reply_llm = lambda: REPLY

# ── the rest of the world, faked offline (same fakes as scripts/check_meta_intent.py) ────────────────
KV, HISTORY, SENT, FOLLOWUPS, ALERTS = {}, {}, [], [], []


class _Redis:
    def get(self, k): return KV.get(k)
    def set(self, k, v, *a, **kw): KV[k] = v; return True
    def setex(self, k, ttl, v): KV[k] = v; return True
    def mget(self, keys): return [KV.get(k) for k in keys]
    def delete(self, *keys): [KV.pop(k, None) for k in keys]
    def incr(self, k): KV[k] = KV.get(k, 0) + 1; return KV[k]
    def hset(self, k, f, v): KV.setdefault(k, {})[f] = v; return 1
    def hexists(self, k, f): return f in KV.get(k, {})
    def pipeline(self): return self
    def execute(self): return []
    def lock(self, *a, **k): return SimpleNamespace(acquire=lambda *a, **k: True, release=lambda: None)
    def __getattr__(self, name): return lambda *a, **k: None


class _AsyncRedis:
    async def get(self, k): return KV.get(k)
    async def set(self, k, v, ex=None, nx=False): KV[k] = v; return True
    async def delete(self, k): KV.pop(k, None)


async def _send(phone, msg, *a, **k): SENT.append(msg); return True
async def _send_media(phone, url, *a, **k): SENT.append(f"[MEDIA] {url}"); return True
async def _save_message(phone, role, text, *a, **k): HISTORY.setdefault(phone, []).append({"role": role, "content": text})
async def _history(phone, *a, **k): return [dict(t) for t in HISTORY.get(phone, [])]
async def _noop(*a, **k): return None
async def _assign(phone, agent): return ah.NOT_INTERAKT_CHANNEL if phone.startswith(("ig_", "fb_")) else ah.ASSIGNED
async def _followup_send(phone, msg, *a, **k): FOLLOWUPS.append(msg); return {"message_id": "m"}
_real_sleep = asyncio.sleep


async def _fast_sleep(delay, result=None):  # the bot sleeps to look human; the simulator does not wait
    await _real_sleep(0)
    return result

cs.redis_conn = chat_history.redis_conn = ah.redis_conn = _Redis()
redis_client.get_async_redis_connection = tasks.get_async_redis_connection = lambda: _AsyncRedis()
tasks.get_recent_history_async = _history
tasks.save_message_async = ah.save_message_async = ch.save_message_async = _save_message
tasks.send_text_message_async = ah.send_text_message_async = ch.send_text_message_async = _send
for _name in ("send_image_message_async", "send_video_message_async", "send_document_message_async"):
    if hasattr(ch, _name):
        setattr(ch, _name, _send_media)
interakt.send_video_message_async = _send_media  # the ad welcome's video (tasks imports it when it sends)
tasks.log_message_async = ah.log_message_async = ch.log_message_async = _noop
tasks.assign_chat_to_agent_async = _noop
ah.assign_chat_to_agent_detailed_async = _assign
tasks.log_lead_action = lead_logger.log_lead_action = lambda *a, **k: None
meta_client.get_lead_name_async = _noop
asyncio.sleep = _fast_sleep

worker.supabase = SimpleNamespace(table=lambda name: SimpleNamespace(
    update=lambda *a, **k: SimpleNamespace(eq=lambda *a, **k: SimpleNamespace(execute=lambda: None))))
worker.redis_conn = cs.redis_conn
worker.get_user_state, worker.save_user_state = cs.get_user_state, cs.save_user_state
worker.send_text_message_async = _followup_send
worker.send_video_message_async = worker.save_message_async = worker.log_message_async = _noop

# ── the conversations ────────────────────────────────────────────────────────────────────────────────
PITCH = ("Hello Sir, I’ve come across your recent edits and feel there’s room to make the content even more engaging "
         "and professional, especially for a business of your scale. I’d be happy to edit your videos if you’re interested.")
GENUINE = "Kathak classes ki fees kitni hai aur timing kya hai?"
HR_NUMBER = "96256 20061"
UNREGISTERED_AD = {"ad_id": "999000111"}
AD_ASK = "Which course would you like to know the details of?"  # first line of settings.ad_course_question in data/meta_campaigns.json
YOGA_OFFER = "₹600 / 3-month offer"  # data/ad_campaigns.json


def T(text, intent, expect, lang="English", **kw):
    """One customer message. intent = the label gpt-4o-mini is ASSUMED to give it; expect = what the bot must do:
    REPLIED | SILENT | KILLED (switched off by this message) | HANDOFF (team told) | HR (HR number sent)."""
    return dict(text=text, intent=intent, expect=expect, lang=lang, **kw)


def S(name, turns, phone="ig_", state=None, followups=None, note="", bug=""):
    """bug = a real defect this conversation exposes and nobody has fixed yet: it is listed, not counted as a failure,
    and the run complains when the conversation starts passing (so the marker gets removed)."""
    return dict(name=name, turns=turns, phone=phone, state=state or {}, followups=followups, note=note, bug=bug)


SCENARIOS = [
    S("1. The video-editor pitch (ig_seriouss, 17 Dec): no reply, AI off, no follow-ups", [
        T(PITCH, "spam", "KILLED"),
        T("Hi again", "greeting", "SILENT"),
        T("what are the fees?", "course", "SILENT"),
    ], followups="none"),
    S("2. A real Hinglish lead: hello, fees, ok, batch, number, payment link", [
        T("hi", "greeting", "REPLIED"),
        T("Yoga ki fees kitni hai?", "course", "REPLIED", lang="Hinglish"),
        T("ok", "course", "REPLIED"),
        T("7 baje wala", "course", "REPLIED", lang="Hinglish"),
        T("9876543210", "course", "REPLIED"),
        T("Payment link bhej do", "course", "REPLIED", lang="Hinglish"),
    ], followups="some"),
    S("3. Looks like spam, is a real enquiry (the model reads it right)", [
        T("Can I subscribe to the monthly plan?", "course", "REPLIED"),
        T("Do you have a YouTube channel where I can see the classes?", "course", "REPLIED"),
        T("Hello friend, I want to learn guitar", "course", "REPLIED"),
    ], followups="some"),
    S("4. The model's worst mistake on a real lead who has already asked: silence, never the kill", [
        T(GENUINE, "course", "REPLIED", lang="Hinglish"),
        T("Can I follow you for updates about new batches?", "spam", "SILENT"),
        T("Is there a free demo class?", "course", "REPLIED"),
        T("Is your page verified? I want to be sure before paying", "spam", "SILENT"),
        T("Fees kitni hai?", "course", "REPLIED", lang="Hinglish"),
    ], followups="some"),
    S("4b. KNOWN RISK: the same mistake on a lead's FIRST message switches the AI off", [
        T("Is your page verified? I want to be sure before paying", "spam", "KILLED"),
        T("Hello? I want to join yoga", "course", "SILENT"),
    ], followups="none", note="one wrong 'spam' label on a first message is the only single-label kill; only the CRM can resume"),
    S("5. An ad click is always a course enquiry, whatever it says (the model is not even asked)", [
        T("Follow my page 🙏", "spam", "REPLIED", ref={"ad_id": "123456"}),
    ], followups="some"),
    S("6. A job seeker: the HR number once, no sales reply, no follow-ups", [
        T("Hiring hai kya?", "hr", "HR", lang="Hinglish"),
        T("Hiring hai kya?", "hr", "SILENT", lang="Hinglish"),
    ], followups="none"),
    S("6b. A job seeker whose FIRST message names a course ('dance'): should get the HR number, not the sales welcome", [
        T("Mujhe aapke yahan dance teacher ki job chahiye", "hr", "HR", lang="Hinglish"),
        T("Mujhe aapke yahan dance teacher ki job chahiye", "hr", "SILENT", lang="Hinglish"),
    ], followups="none", bug="handle_ai_reply_async's first-contact welcome (campaign_loader.match_campaign -> "
                             "detect_course_from_text) sees the course word and sends the ₹600 ad welcome; the extractor, and so the HR "
                             "rule, never runs. The HR number only goes out on the 2nd message."),
    S("7. The extractor says HR but the second check says course: a real enquiry is never sent to HR", [
        T("I am a yoga teacher myself, want to learn kathak", "course", "REPLIED", flags={"wants_hr": True}),
    ], followups="some"),
    S("8. An existing student needs a person: the team is told, the AI mutes", [
        T("I joined your kathak class last month, I haven't got the class link today", "team", "HANDOFF"),
    ], followups="none"),
    S("9. Only a hello: a reply each time, no follow-ups, never switched off", [
        T("Hey there", "greeting", "REPLIED"),
        T("Hey there", "greeting", "REPLIED"),
        T("Hey there", "greeting", "REPLIED"),
    ], followups="none"),
    S("10. Compliments and noise: 4 are tolerated, the 5th switches the AI off", [
        T("Superb reel mam, loved the costumes", "ignore", "SILENT"),
        T("Amazing performance!", "ignore", "SILENT"),
        T("Bahut sundar video hai", "ignore", "SILENT", lang="Hinglish"),
        T("asdfgh", "ignore", "SILENT"),
        T("Loved the event", "ignore", "KILLED"),
    ], followups="none"),
    S("10b. The same noise with one real question in the middle: a lead from then on, so answered, never switched off", [
        T("Superb reel mam, loved the costumes", "ignore", "SILENT"),
        T("Amazing performance!", "ignore", "SILENT"),
        T("Yoga ki fees kitni hai?", "course", "REPLIED", lang="Hinglish"),
        T("Bahut sundar video hai", "ignore", "REPLIED", lang="Hinglish"),
        T("asdfgh", "ignore", "REPLIED"),
        T("Loved the event", "ignore", "REPLIED"),
        T("Thank you so much", "ignore", "REPLIED"),
    ]),
    S("11. A paid student sending promo-looking text is always answered, never switched off", [
        T("Please like and share my video", "spam", "REPLIED") for _ in range(6)
    ], state={"payment_status": "PAID", "stage": "ENROLLED", "course": "kathak"}),
    S("12. A lead who was sent a payment QR is always answered, never switched off", [
        T("Please like and share my video", "spam", "REPLIED") for _ in range(6)
    ], state={"qr_code_sent": True, "course": "kathak"}),
    S("13. WhatsApp is untouched: the same pitch gets the normal AI answer, no gate, no classifier call", [
        T(PITCH, "spam", "REPLIED"),
    ], phone="919999000111", state={"is_target_ad": True}),
    # Photos / voice notes / videos reach the bot as "[MEDIA:kind]" (src/api/meta_routes.py). The model label given here is
    # deliberately bad ("spam"): if the gate ever asked the model about a photo, these conversations would fail.
    S("15. A stranger's first message is a voice note: told to type it, never switched off, no follow-ups", [
        T("[MEDIA:audio]", "spam", "REPLIED"),
    ], followups="none"),
    S("15b. Five photos / voice notes in a row, then a real question: never switched off, the question is answered", [
        T("[MEDIA:image]", "spam", "REPLIED"), T("[MEDIA:audio]", "ignore", "REPLIED"), T("[MEDIA:video]", "spam", "REPLIED"),
        T("[MEDIA:image]", "ignore", "REPLIED"), T("[MEDIA:audio]", "spam", "REPLIED"),
        T(GENUINE, "course", "REPLIED", lang="Hinglish"),
    ], followups="some"),
    S("15c. A photo does not make a spammer 'engaged': the pitch that follows is still switched off", [
        T("[MEDIA:image]", "spam", "REPLIED"),
        T(PITCH, "spam", "KILLED"),
    ], followups="none"),
    S("15d. A lead the AI was switched off for sends a photo: still silent", [
        T(PITCH, "spam", "KILLED"),
        T("[MEDIA:image]", "course", "SILENT"),
    ], followups="none"),
    # Ad leads (Instagram / Facebook): course unknown -> "which course?" (no buttons); course known -> offer + video + "offer activated".
    S("16. Ad lead, ad names no course, says hi: asked which course; 'Yoga' gets the yoga offer + video", [
        T("Hi", "greeting", "REPLIED", ref=UNREGISTERED_AD, says=[AD_ASK], lacks=["₹600"]),
        T("Yoga", "course", "REPLIED", says=[YOGA_OFFER, "[MEDIA]", "activated"], lacks=[AD_ASK]),
        T("Fees kitni hai?", "course", "REPLIED", lang="Hinglish", lacks=[AD_ASK, "activated"]),
    ], followups="some"),
    S("16b. Same lead answers 'dance' / 'kathak' in a sentence: that course's welcome", [
        T("Hello", "greeting", "REPLIED", ref=UNREGISTERED_AD, says=[AD_ASK]),
        T("mujhe kathak sikhna hai", "course", "REPLIED", lang="Hinglish", says=["₹1,500", "[MEDIA]"], lacks=[AD_ASK]),
    ], followups="some"),
    S("16c. The answer is a question, not a course: asked once, then the AI answers, no offer welcome", [
        T("Hi", "greeting", "REPLIED", ref=UNREGISTERED_AD, says=[AD_ASK]),
        T("What are the fees?", "course", "REPLIED", lacks=[AD_ASK, "activated", "[MEDIA]"]),
        T("ok", "course", "REPLIED", lacks=[AD_ASK, "activated", "[MEDIA]"]),
    ], followups="some"),
    S("16d. The first message already names the course (ad id not registered): welcome at once, no question", [
        T("Yoga ki fees kitni hai?", "course", "REPLIED", lang="Hinglish", ref=UNREGISTERED_AD,
          says=[YOGA_OFFER, "[MEDIA]", "activated"], lacks=[AD_ASK]),
    ], followups="some"),
    S("16e. A registered yoga ad: its course is known, welcome at once, no question", [
        T("Hi", "greeting", "REPLIED", ref={"ad_id": "120251036038770010"}, says=[YOGA_OFFER, "[MEDIA]"], lacks=[AD_ASK]),
    ], followups="some"),
    S("16f. Ad referral without an ad id (source ADS): still an ad lead, asked; the greeting gate sends no follow-ups first", [
        T("Hi", "greeting", "REPLIED", ref={"source": "ADS", "type": "OPEN_THREAD"}, says=[AD_ASK]),
        T("Kathak", "course", "REPLIED", says=["₹1,500", "[MEDIA]"], lacks=[AD_ASK]),
    ], followups="some"),
    S("16g. Not an ad (no referral): no question, the normal AI greeting", [
        T("Hi", "greeting", "REPLIED", lacks=[AD_ASK]),
    ], followups="none"),
    S("16h. An m.me link is not an ad", [
        T("Hi", "greeting", "REPLIED", ref={"ref": "abc", "source": "SHORTLINK", "type": "OPEN_THREAD"}, lacks=[AD_ASK]),
    ], followups="none"),
    S("16i. WhatsApp is untouched: an ad lead there is never asked the course question", [
        T("Hi", "greeting", "REPLIED", ref=UNREGISTERED_AD, lacks=[AD_ASK]),
    ], phone="919999000111", state={"is_target_ad": True}),
]

# gpt-4o-mini's formatting accidents, on a real enquiry and on the pitch. (quirk, outcome on a real enquiry, on the pitch)
QUIRKS = [
    ("fenced", "REPLIED", "KILLED", ""),          # ```json ... ```: the bot strips the fence
    ("timeout", "REPLIED", "REPLIED", "model down: fails open, so the pitch is answered"),
    ("ratelimit", "REPLIED", "REPLIED", "429: fails open, so the pitch is answered"),
    ("empty", "REPLIED", "REPLIED", "empty output: fails open, so the pitch is answered"),
    ("truncated", "REPLIED", "REPLIED", "cut-off JSON: fails open, so the pitch is answered"),
    ("prose", "REPLIED", "REPLIED", "text before the JSON: fails open, so the pitch is answered"),
    ("upper", "REPLIED", "REPLIED", "KNOWN GAP: label 'Spam' is not 'spam', so it fails open (unlikely, the prompt gives lower case)"),
    ("other_label", "REPLIED", "REPLIED", "label outside the list fails open (unlikely)"),
]
for _q, _real, _pitch, _why in QUIRKS:
    SCENARIOS.append(S(f"14. gpt-4o-mini quirk '{_q}' on a real enquiry: still answered", [
        T(GENUINE, "course", _real, lang="Hinglish", quirk=_q)]))
    SCENARIOS.append(S(f"14. gpt-4o-mini quirk '{_q}' on the pitch", [T(PITCH, "spam", _pitch, quirk=_q)], note=_why))


# ── the runner ───────────────────────────────────────────────────────────────────────────────────────
def team_lines():
    return set(tasks._TEAM_WILL_REPLY.values())


def outcome_of(phone, sent, was_killed):
    """REPLIED | SILENT | KILLED (switched off by this message) | HANDOFF (team told) | HR (HR number sent)."""
    if cs.is_ai_killed(phone) and not was_killed:
        return "KILLED"
    if any(HR_NUMBER in s for s in sent):
        return "HR"
    if sent and cs.is_escalated(phone) and sent[0] in team_lines():
        return "HANDOFF"
    return "REPLIED" if sent else "SILENT"


async def sweep(phone):
    """Let the follow-up worker run until it has nothing due: how many follow-ups would this lead get?"""
    FOLLOWUPS.clear()
    for _ in range(12):
        state = cs.get_user_state(phone)
        due = state.get("next_followup_due_at")
        if not due or cs.is_ai_killed(phone) or cs.is_escalated(phone):
            break
        await worker.process_single_lead({"phone": phone, "follow_up_count": state.get("follow_up_count", 0)}, float(due) + 1)
        await _real_sleep(0)
    return len(FOLLOWUPS)


async def run(scn, index):
    phone = scn["phone"] if scn["phone"] != "ig_" else f"ig_{9000 + index}"
    for box in (KV, HISTORY, cs._memory_sessions):
        box.clear()
    cs.save_user_state(phone, {**cs.get_user_state(phone), **scn["state"]})
    problems, lines = [], []
    for turn in scn["turns"]:
        SENT.clear(); ALERTS.clear(); Gpt4oMini.calls = []; UNSCRIPTED.clear()
        Gpt4oMini.turn = turn
        was_killed = cs.is_ai_killed(phone)
        with contextlib.redirect_stdout(io.StringIO()):  # the bot's own debug prints are noise here
            await tasks._execute_pipeline_async(phone, turn["text"], turn.get("ref") or {})
        for _ in range(3):
            await _real_sleep(0)  # let the fire-and-forget saves finish
        sent = list(SENT)
        got = outcome_of(phone, sent, was_killed)
        ok = got == turn["expect"]
        if not ok:
            problems.append(f"{turn['text'][:50]!r}: expected {turn['expect']}, got {got}")
        if UNSCRIPTED:
            problems.append(f"unscripted model call: {UNSCRIPTED[0]}")
        for word in turn.get("says", ()):  # what this turn's messages must contain / must not contain
            if not any(word in s for s in sent):
                problems.append(f"{turn['text'][:30]!r}: nothing sent contains {word!r}")
        for word in turn.get("lacks", ()):
            if any(word in s for s in sent):
                problems.append(f"{turn['text'][:30]!r}: a message contains {word!r}")
        calls = ",".join(Gpt4oMini.calls) or "none"
        shown = (sent[0] if sent else "(no reply)").replace("\n", " ")[:90]
        lines.append(f"  👤 {turn['text'][:100]}\n     🧠 model label: {turn['intent']:<8} calls: {calls}\n"
                     f"     🤖 {shown}\n     {'✅' if ok else '❌'} {got}" + ("" if ok else f"  (wanted {turn['expect']})"))
    UNSCRIPTED.clear()
    with contextlib.redirect_stdout(io.StringIO()):
        sent_followups = await sweep(phone)
    if UNSCRIPTED:
        problems.append(f"the follow-up worker made a model call the simulator has no script for: {UNSCRIPTED[0]}")
    want = scn["followups"]
    if want == "none" and sent_followups:
        problems.append(f"expected no follow-ups, the lead got {sent_followups}")
    if want == "some" and not sent_followups:
        problems.append("expected follow-ups to keep running for this lead, got none")
    if want:
        lines.append(f"  ⏱  follow-ups this lead would get: {sent_followups}  ({'as expected' if not any('follow-up' in p for p in problems) else 'WRONG'})")
    if scn["note"]:
        lines.append(f"  ⚠  {scn['note']}")
    if scn["bug"]:
        lines.append(f"  🐞 KNOWN BUG, not fixed: {scn['bug']}")
    if scn["bug"] and not problems:
        problems.append("this conversation now passes: the bug looks fixed, remove its bug= marker")
        scn["bug"] = ""
    mark = "🐞" if (problems and scn["bug"]) else "✅" if not problems else "❌"
    if not QUIET:
        print(f"\n━━ {scn['name']}  {mark}\n" + "\n".join(lines))
    return problems


async def main():
    failures, bugs = {}, {}
    for i, scn in enumerate(SCENARIOS):
        problems = await run(scn, i)
        if problems:
            (bugs if scn["bug"] else failures)[scn["name"]] = problems
    ok = len(SCENARIOS) - len(failures) - len(bugs)
    print(f"\n{'=' * 78}\n{ok}/{len(SCENARIOS)} conversations behaved as expected, {len(bugs)} known bug(s), {len(failures)} unexpected")
    for name, problems in failures.items():
        print(f"❌ {name}\n   " + "\n   ".join(problems))
    for name, problems in bugs.items():
        print(f"🐞 {name}\n   " + "\n   ".join(problems))
    print("The model labels are ASSUMED (a stand-in, not the real gpt-4o-mini): this proves what the BOT does with them.")
    return 1 if failures else 0


# ── 1000 DMs: every message of scripts/dm_cases.py as a lead's FIRST message and again in the MIDDLE of a chat ─────────
WANT = {"R": {"REPLIED"}, "O": {"REPLIED", "SILENT"}, "T": {"HANDOFF"}, "H": {"HR"}, "G": {"REPLIED"},
        "S": {"KILLED", "SILENT"}, "N": {"SILENT"}}  # what the BUSINESS wants for each kind of sender (a lead's noise: a reply)
EXPECT = {"course": {"REPLIED"}, "greeting": {"REPLIED"}, "team": {"HANDOFF"}, "hr": {"HR"}, "ignore": {"SILENT"}}  # label -> rule


def rule_says(case, position, label):
    """What the documented rules say the bot does with this label. Independent of the bot's code."""
    text = case["text"]
    if case["truth"] == "O":
        return {"REPLIED", "SILENT"}  # the assistant records the opt-out: answered or not, never switched off
    if tasks.parse_mobile_number(text) and not any(c.isalpha() for c in text):
        return {"REPLIED"}  # a bare number is a course lead, no model asked
    if position == "first" and not any(c.isalnum() for c in text):
        return {"SILENT"}  # only emoji, and no chat yet: no model asked
    if label == "spam":
        return {"KILLED"} if position == "first" else {"SILENT"}  # a lead who already asked is never switched off for one spam line
    if label == "ignore" and position == "mid":
        return {"REPLIED"}  # from a lead, "ignore" only means unclear
    return EXPECT[label]


async def one_dm(case, position, index, label=None):
    first = position == "first"
    phone = f"ig_{(100000 if first else 200000) + index}"
    for box in (KV, HISTORY, cs._memory_sessions):
        box.clear()
    state = {} if first else {"course": "kathak", "dm_engaged": True, "welcome_sent": True, "is_target_ad": True}
    if not first:
        HISTORY[phone] = [{"role": "user", "content": "Kathak fees?"},
                          {"role": "assistant", "content": "Which batch suits you, morning or evening?"}]
    cs.save_user_state(phone, {**cs.get_user_state(phone), **state})
    label = label or (case["label"] if first else case["mid_label"])
    Gpt4oMini.turn = dict(text=case["text"], intent=label, lang=case["lang"], flags=case["flags"])
    SENT.clear(); ALERTS.clear(); UNSCRIPTED.clear()
    Gpt4oMini.calls = []
    with contextlib.redirect_stdout(io.StringIO()):
        await tasks._execute_pipeline_async(phone, case["text"], {})
    for _ in range(3):
        await _real_sleep(0)
    other = [u for u in UNSCRIPTED if not u.startswith("You are a native translator")]  # the translator is only a fallback
    return dict(position=position, text=case["text"], lang=case["lang"], truth=case["truth"] if first else case["mid_truth"],
                label=label, outcome=outcome_of(phone, list(SENT), False), calls=list(Gpt4oMini.calls),
                armed=bool(cs.get_user_state(phone).get("next_followup_due_at")), other_calls=other, tag=case["tag"],
                rule=rule_says(case, position, label))


async def run_thousand():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import dm_cases
    cases = dm_cases.CASES
    rows = [await one_dm(c, pos, i) for pos in ("first", "mid") for i, c in enumerate(cases)]
    names = {"R": "real enquiry", "O": "asked us to stop", "T": "needs the team", "H": "job seeker", "G": "only a hello",
             "S": "spam / pitch", "N": "noise / compliment"}
    cols = ("REPLIED", "SILENT", "KILLED", "HANDOFF", "HR")
    for pos, title in (("first", "AS THE LEAD'S FIRST MESSAGE"), ("mid", "IN THE MIDDLE OF A COURSE CHAT (lead already asked, course saved)")):
        part = [r for r in rows if r["position"] == pos]
        print(f"\n{'=' * 92}\n{title}: {len(part)} messages\n{'sender is':<22}{'n':>5}" + "".join(f"{c:>10}" for c in cols) + "   business-right")
        for truth in "ROTHGSN":
            sub = [r for r in part if r["truth"] == truth]
            if sub:
                want = {"REPLIED"} if (truth, pos) == ("N", "mid") else WANT[truth]
                good = sum(r["outcome"] in want for r in sub)
                print(f"{names[truth]:<22}{len(sub):>5}" + "".join(f"{sum(r['outcome'] == c for r in sub):>10}" for c in cols) + f"   {good}/{len(sub)}")
        off_rule = [r for r in part if r["outcome"] not in r["rule"]]
        print(f"bot did what the rules say for the label: {len(part) - len(off_rule)}/{len(part)}")
        for r in off_rule[:12]:
            print(f"   ✗ {r['text'][:62]!r} label={r['label']} rule={sorted(r['rule'])} got={r['outcome']}")
        lost = [r for r in part if r["truth"] == "R" and r["outcome"] != "REPLIED"]
        print(f"REAL ENQUIRIES NOT ANSWERED: {len(lost)}/{sum(r['truth'] == 'R' for r in part)}")
        for r in lost[:15]:
            print(f"   ✗ {r['text'][:62]!r} model-label={r['label']} -> {r['outcome']}")
        leaked = [r for r in part if r["truth"] == "S" and r["outcome"] == "REPLIED"]
        print(f"SPAM THAT GOT A SALES REPLY: {len(leaked)}/{sum(r['truth'] == 'S' for r in part)}")
        for r in leaked[:8]:
            print(f"   ✗ {r['text'][:62]!r}")
    first = [r for r in rows if r["position"] == "first"]
    print(f"\n{'=' * 92}\nFollow-ups: real enquiries that were answered AND have a follow-up armed: "
          f"{sum(r['armed'] for r in first if r['truth'] == 'R' and r['outcome'] == 'REPLIED')}/"
          f"{sum(r['truth'] == 'R' and r['outcome'] == 'REPLIED' for r in first)};  spam / noise still armed for follow-ups: "
          f"{sum(r['armed'] for r in first if r['truth'] in 'SN')}/{sum(r['truth'] in 'SN' for r in first)}")
    print("Real enquiries by language (first message): " + ", ".join(
        f"{lang} {sum(r['outcome'] == 'REPLIED' for r in first if r['truth'] == 'R' and r['lang'] == lang)}/"
        f"{sum(r['truth'] == 'R' and r['lang'] == lang for r in first)}"
        for lang in sorted({r["lang"] for r in first if r["truth"] == "R"})))
    # ── what ONE wrong label does to a real enquiry (the real model will sometimes be wrong) ──
    real = [(i, c) for i, c in enumerate(cases) if c["truth"] == "R" and c["tag"] != "ctx"]
    print(f"\nIf the model gets a REAL enquiry wrong ({len(real)} real enquiries, each forced to the wrong label):")
    for pos in ("first", "mid"):
        for wrong in ("spam", "ignore"):
            outs = [(await one_dm(c, pos, i, label=wrong))["outcome"] for i, c in real]
            print(f"   {pos:<5} message labelled '{wrong:<6}': " + ", ".join(f"{o} {outs.count(o)}" for o in cols if o in outs))
    # ── cost and surprises ──
    calls = [k for r in rows for k in r["calls"]]
    print(f"\nModel calls over {len(rows)} messages: classifier {calls.count('dm')}, extractor {calls.count('extract')}, "
          f"reply {calls.count('reply')}  (avg {len(calls) / len(rows):.2f} per message)")
    stray = sorted({u for r in rows for u in r["other_calls"]})
    print(f"Model calls the simulator had no script for: {len(stray)}" + ("".join(f"\n   {u}" for u in stray[:5]) if stray else ""))
    if "--csv" in sys.argv:
        import csv
        path = sys.argv[sys.argv.index("--csv") + 1]
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["position", "message", "language", "sender_really_is", "model_label_assumed", "bot_did", "rule_says",
                        "follow_up_armed", "model_calls", "kind"])
            for r in rows:
                w.writerow([r["position"], r["text"], r["lang"], names[r["truth"]], r["label"], r["outcome"],
                            "/".join(sorted(r["rule"])), r["armed"], "+".join(r["calls"]) or "none", r["tag"]])
        print(f"All {len(rows)} results: {path}")
    return 0




# ── photos, voice notes, videos, reels, stickers (--media) ───────────────────────────────────────────────────────────
class _Req:
    def __init__(self, body): self.body = body
    async def json(self): return self.body


def _dm(message=None, obj="instagram", sender="U1", **extra):
    """A Meta webhook body with one DM event. Shapes follow Meta's message webhook; not copied from a real server log."""
    event = {"sender": {"id": sender}, "recipient": {"id": "PAGE_1"}, **extra}
    if message is not None:
        event["message"] = message
    return {"object": obj, "entry": [{"id": "PAGE_1", "messaging": [event]}]}


def _file(kind, text=None, **payload):
    message = {"mid": "m1", "attachments": [{"type": kind, "payload": {"url": "https://cdn.example/file", **payload}}]}
    return {**message, "text": text} if text else message


MEDIA_EVENTS = [  # (what the lead sent, webhook body, the text the bot must receive; None = nothing reaches the bot)
    ("typed text (control)", _dm({"mid": "m1", "text": "Kathak fees kitni hai?"}), "Kathak fees kitni hai?"),
    ("photo / screenshot", _dm(_file("image")), "[MEDIA:image]"),
    ("voice note", _dm(_file("audio")), "[MEDIA:audio]"),
    ("video", _dm(_file("video")), "[MEDIA:video]"),
    ("PDF / file", _dm(_file("file")), "[MEDIA:file]"),
    ("shared reel", _dm(_file("ig_reel")), "[MEDIA:ig_reel]"),
    ("shared post", _dm(_file("share")), "[MEDIA:share]"),
    ("photo + typed text together", _dm(_file("image", text="payment kar diya, screenshot dekho")), "payment kar diya, screenshot dekho"),
    ("reply to our story (typed)", _dm({"mid": "m1", "text": "Kathak fees?", "reply_to": {"story": {"id": "s1"}}}), "Kathak fees?"),
    ("Facebook: photo", _dm(_file("image"), obj="page"), "[MEDIA:image]"),
    ("Facebook: voice note", _dm(_file("audio"), obj="page"), "[MEDIA:audio]"),
    ("story mention (a tag, not a message)", _dm(_file("story_mention")), None),
    ("heart", _dm(_file("like_heart")), None),
    ("Facebook sticker (a photo with a sticker id)", _dm(_file("image", sticker_id=369239263222822), obj="page"), None),
    ("reaction on our message", _dm(None, reaction={"mid": "m0", "action": "react", "reaction": "love", "emoji": "❤️"}), None),
    ("a message Instagram cannot show", _dm({"mid": "m1", "is_unsupported": True}), None),
]


async def say(phone, turn):
    """One customer message through the real pipeline; returns what the bot sent."""
    SENT.clear(); ALERTS.clear(); Gpt4oMini.calls = []; UNSCRIPTED.clear()
    Gpt4oMini.turn = turn
    with contextlib.redirect_stdout(io.StringIO()):
        await tasks._execute_pipeline_async(phone, turn["text"], {})
    for _ in range(3):
        await _real_sleep(0)
    return list(SENT)


def fresh_lead(phone, mid=True, **state):
    """mid=True: a lead already in a Kathak chat (as in the 1000-case run). mid=False: a stranger's first message."""
    for box in (KV, HISTORY, cs._memory_sessions):
        box.clear()
    if mid or state:
        cs.save_user_state(phone, {**cs.get_user_state(phone), **({"course": "kathak", "dm_engaged": True, "welcome_sent": True,
                                                                  "is_target_ad": True} if mid else {}), **state})


async def run_media():
    from fastapi import BackgroundTasks
    os.environ["META_LOG_ONLY"] = os.environ["META_PAGE_ID"] = ""
    seen = []

    async def enqueue(phone, text, referral=None): seen.append((phone, text))  # stands for batching -> _execute_pipeline_async
    meta_routes.add_message_to_batch_async = enqueue

    async def webhook(body):
        seen.clear()
        with contextlib.redirect_stdout(io.StringIO()):
            await meta_routes.receive_meta_webhook(_Req(body), BackgroundTasks())
        return list(seen)

    print("1. WHAT REACHES THE BOT (the real webhook function, src/api/meta_routes.py::receive_meta_webhook)")
    for name, body, want in MEDIA_EVENTS:
        got = [t for _, t in await webhook(body)]
        assert got == ([want] if want else []), f"{name!r}: the bot should get {want!r}, got {got}"
        print(f"   {name:<46}" + (f"reaches the bot as {want!r}" if want else "not a message to answer: ignored"))

    print("\n2. A LEAD WHO ALREADY GOT ONE FOLLOW-UP WRITES BACK (real webhook, pipeline and follow-up worker)")
    print(f"   {'lead then sends':<18}{'saved msgs':>11}{'follow-up counter':>19}{'clock restarted':>17}{'bot replied':>13}{'model calls':>22}{'follow-ups still coming':>25}")
    for i, kind in enumerate(("a voice note", "typed text")):
        phone = f"ig_{8100 + i}"
        fresh_lead(phone)
        await say(phone, T(GENUINE, "course", "REPLIED"))  # the bot answers; its follow-up clock starts
        state = cs.get_user_state(phone)
        with contextlib.redirect_stdout(io.StringIO()):
            await worker.process_single_lead({"phone": phone, "follow_up_count": state.get("follow_up_count", 0)}, float(state["next_followup_due_at"]) + 1)
        was, saved_before = cs.get_user_state(phone), len(HISTORY.get(phone, []))
        if kind == "typed text":
            text = "Haan batao, timing kya hai?"
        else:
            [(who, text)] = await webhook(_dm(_file("audio"), sender=phone[3:]))
            assert who == phone, "the webhook queued the voice note for a different lead"
        sent = await say(phone, T(text, "course" if kind == "typed text" else "spam", "REPLIED"))  # "spam" for the voice note: a model call would show
        now = cs.get_user_state(phone)
        with contextlib.redirect_stdout(io.StringIO()):
            coming = await sweep(phone)
        restarted = now.get("updated_at") != was.get("updated_at")
        print(f"   {kind:<18}{len(HISTORY.get(phone, [])) - saved_before:>11}{str(was.get('follow_up_count')) + ' -> ' + str(now.get('follow_up_count')):>19}"
              f"{('yes' if restarted else 'no'):>17}{('yes' if sent else 'no'):>13}{','.join(Gpt4oMini.calls) or 'none':>22}{coming:>25}")
        assert sent and restarted and now.get("follow_up_count") == 0 and not cs.is_ai_killed(phone), kind
        if kind == "a voice note":
            assert not Gpt4oMini.calls, "a voice note must not cost a model call"
            assert "voice notes" in sent[0], sent[0]
    print("   (a voice note gets the 'please type it' line and stops the old follow-ups; like on WhatsApp, none is armed after it)")

    print("\n3. A CHAT THE TEAM IS HANDLING (the AI stays out; the team is alerted when the lead writes)")
    for kind, text in (("types a message", "Kab call karoge aap?"), ("sends a voice note", "[MEDIA:audio]")):
        phone = "ig_8200"
        fresh_lead(phone, mid=False)
        await say(phone, T("Mujhe aapki team se baat karni hai", "team", "HANDOFF"))
        sent = await say(phone, T(text, "course", "SILENT"))
        print(f"   lead {kind:<20}-> AI silent: {not sent}")
        assert not sent, (kind, sent)

    print("\n4. A STRANGER'S FIRST MESSAGE IS A VOICE NOTE, AND A PAID LEAD WHO STILL OWES THEIR NUMBER SENDS A SCREENSHOT")
    phone = "ig_8300"
    fresh_lead(phone, mid=False)
    sent = await say(phone, T("[MEDIA:audio]", "spam", "REPLIED"))
    state = cs.get_user_state(phone)
    print(f"   stranger : model calls {','.join(Gpt4oMini.calls) or 'none'}; says {sent[0][:70]!r}; engaged={bool(state.get('dm_engaged'))}, "
          f"killed={cs.is_ai_killed(phone)}, follow-up armed={bool(state.get('next_followup_due_at'))}")
    assert sent and not Gpt4oMini.calls and not state.get("dm_engaged") and not cs.is_ai_killed(phone) and not state.get("next_followup_due_at")
    phone = "ig_8301"
    fresh_lead(phone, payment_status="PAID", stage="ENROLLED", course="kathak", welcome_sent=True, is_target_ad=True)
    sent = await say(phone, T("[MEDIA:image]", "ignore", "REPLIED"))
    print(f"   paid lead: model calls {','.join(Gpt4oMini.calls) or 'none'}; says {sent[0].splitlines()[-1][:110]!r}")
    assert sent and not Gpt4oMini.calls and "number" in sent[0].lower(), sent

    print("\n5. THE SAME VOICE NOTE ON WHATSAPP (unchanged: Interakt turns it into the text '[MEDIA:audio]')")
    phone = "919876500001"
    fresh_lead(phone)
    sent = await say(phone, T("[MEDIA:audio]", "course", "REPLIED"))
    print(f"   model calls: {','.join(Gpt4oMini.calls) or 'none'};  bot says: {(sent[0] if sent else '(nothing)')[:110]!r}")
    assert sent and not Gpt4oMini.calls
    print("\nAll media checks passed. The model is a stand-in; none of these depend on a label (media is never classified).")
    return 0


sys.exit(asyncio.run(run_media() if "--media" in sys.argv else run_thousand() if "--1000" in sys.argv else main()))
