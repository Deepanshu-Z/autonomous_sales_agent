"""Simulator: the REAL Instagram / Facebook bot (gate -> extractor -> reply -> state -> follow-up sweeper) talking to a
stand-in for gpt-4o-mini. Nothing is sent, no API / Supabase / Redis / Telegram is reached.

What is real:   every line of src/ that runs between "a DM arrives" and "the bot has answered or stayed silent".
What is faked:  only the model. `Gpt4oMini` is a drop-in for ChatOpenAI(model="gpt-4o-mini"): the same `ainvoke(messages)`
                call, the same messages (the real prompts), an AIMessage back with the same fields, and gpt-4o-mini's
                formatting accidents (```json fences, timeouts, 429s, empty / cut-off output).
What is NOT proven: which LABEL the real model gives a message. Each turn below states the label it assumes (`intent=`),
                written by reading the classifier prompt. A wrong assumption is a wrong test: check the ones you doubt
                with scripts/eval_meta_intent.py (real model, costs cents). This file proves what the BOT does with a label.

Run:  venv/Scripts/python.exe scripts/simulate_meta_bot.py          (prints every conversation, exits 1 on a mismatch)
      venv/Scripts/python.exe scripts/simulate_meta_bot.py -q       (only the summary)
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
             "OPENROUTER_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "HR_PHONE"):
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
from src.services import agent_handoff as ah, agent_summary, meta_client, redis_client  # noqa: E402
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


class _Telegram:
    def __init__(self, *a, **k): pass
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False

    async def post(self, url, json=None):
        ALERTS.append(json["text"])
        return SimpleNamespace(status_code=200, text="ok")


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
agent_summary.httpx = SimpleNamespace(AsyncClient=_Telegram)
agent_summary.get_recent_history_async = tasks.get_recent_history_async = _history
tasks.save_message_async = ah.save_message_async = ch.save_message_async = _save_message
tasks.send_text_message_async = ah.send_text_message_async = ch.send_text_message_async = _send
for _name in ("send_image_message_async", "send_video_message_async", "send_document_message_async"):
    if hasattr(ch, _name):
        setattr(ch, _name, _send_media)
tasks.log_message_async = ah.log_message_async = ch.log_message_async = _noop
tasks.assign_chat_to_agent_async = _noop
ah.assign_chat_to_agent_detailed_async = _assign
tasks.log_lead_action = lead_logger.log_lead_action = lambda *a, **k: None
meta_client.get_lead_name_async = _noop
os.environ["TELEGRAM_BOT_TOKEN"], os.environ["TELEGRAM_CHAT_ID"] = "sim-token", "-100"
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
    S("9. Only a hello: one reply, no follow-ups, never switched off", [
        T("Hey there", "greeting", "REPLIED"),
        T("Hey there", "greeting", "SILENT"),
        T("Hey there", "greeting", "SILENT"),
    ], followups="none"),
    S("10. Compliments and noise: 4 are tolerated, the 5th switches the AI off", [
        T("Superb reel mam, loved the costumes", "ignore", "SILENT"),
        T("Amazing performance!", "ignore", "SILENT"),
        T("Bahut sundar video hai", "ignore", "SILENT", lang="Hinglish"),
        T("asdfgh", "ignore", "SILENT"),
        T("Loved the event", "ignore", "KILLED"),
    ], followups="none"),
    S("10b. The same noise with one real question in the middle: never switched off", [
        T("Superb reel mam, loved the costumes", "ignore", "SILENT"),
        T("Amazing performance!", "ignore", "SILENT"),
        T("Yoga ki fees kitni hai?", "course", "REPLIED", lang="Hinglish"),
        T("Bahut sundar video hai", "ignore", "SILENT", lang="Hinglish"),
        T("asdfgh", "ignore", "SILENT"),
        T("Loved the event", "ignore", "SILENT"),
        T("Thank you so much", "ignore", "SILENT"),
    ]),
    S("11. A paid student sending promo-looking text is never switched off", [
        T("Please like and share my video", "spam", "SILENT") for _ in range(6)
    ], state={"payment_status": "PAID", "stage": "ENROLLED", "course": "kathak"}),
    S("12. A lead who was sent a payment QR is never switched off", [
        T("Please like and share my video", "spam", "SILENT") for _ in range(6)
    ], state={"qr_code_sent": True, "course": "kathak"}),
    S("13. WhatsApp is untouched: the same pitch gets the normal AI answer, no gate, no classifier call", [
        T(PITCH, "spam", "REPLIED"),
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
        if cs.is_ai_killed(phone) and not was_killed:
            got = "KILLED"
        elif any(HR_NUMBER in s for s in sent):
            got = "HR"
        elif sent and cs.is_escalated(phone) and sent[0] in team_lines():
            got = "HANDOFF"
        else:
            got = "REPLIED" if sent else "SILENT"
        ok = got == turn["expect"]
        if not ok:
            problems.append(f"{turn['text'][:50]!r}: expected {turn['expect']}, got {got}")
        if UNSCRIPTED:
            problems.append(f"unscripted model call: {UNSCRIPTED[0]}")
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


sys.exit(asyncio.run(main()))
