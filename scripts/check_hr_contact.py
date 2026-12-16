"""Self-check: a job / teaching / HR message (the extractor flag, confirmed by the DM check) gets the HR number (WhatsApp, Instagram and Facebook), once an hour, with
no sales reply, no sales follow-ups, no escalation and no sales-agent handoff. Whether a message IS an HR matter is the
model's call: scripts/eval_meta_intent.py tests that with the real model. Offline here: fake model, sender, state.
Run: python scripts/check_hr_contact.py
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

# Before any src import: .env points at the live database. load_dotenv never overrides what is already set.
for _key in ("SUPABASE_URL", "SUPABASE_KEY", "REDIS_URL", "UPSTASH_REDIS_REST_URL", "UPSTASH_REDIS_REST_TOKEN",
             "OPENROUTER_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "HR_PHONE"):
    os.environ[_key] = ""
os.environ["OPENAI_API_KEY"] = "offline-check"

from src.core import conversation_handler as ch, intent_classifier as ic
from src.workers import tasks

HR = "+91 96256 20061"
SENT, STORE = [], {}
REAL_EXTRACT = ic.extract_intent_and_state_changes  # part 2 swaps in a fake


async def fake_send(phone, text, *a, **kw):
    SENT.append((phone, text))
    return True


async def fake_save(*a, **kw):
    return None


async def fake_translate(text, language):  # only the language it was asked for matters here
    return text


ch.send_text_message_async, ch.save_message_async, ch.log_message_async = fake_send, fake_save, fake_save
ch._in_customer_language = fake_translate


async def sent_by(coro_factory):
    SENT.clear()
    await coro_factory()
    await asyncio.sleep(0)  # let the fire-and-forget saves finish
    return [t for _, t in SENT]


# ── 1. The reply: the HR number, in the customer's language, once per cooldown ────────────────────
async def part1():
    for language, word in (("English", "HR team directly"), ("Hinglish (Latin script)", "hamari HR team"),
                           ("Hindi", "हमारी HR टीम")):
        state = {"next_followup_due_at": 123}
        out = await sent_by(lambda: ch.send_hr_contact_async("919999000333", state, language))
        assert len(out) == 1 and HR in out[0] and word in out[0], (language, out)
        assert state["next_followup_due_at"] is None and state["hr_contact_sent_at"], state
        assert "is_escalated" not in state, "a real enquiry misread as HR must never be muted"
        again = await sent_by(lambda: ch.send_hr_contact_async("919999000333", state, language))
        assert again == [], "inside the cooldown the number is not repeated"
        state["hr_contact_sent_at"] = int(time.time()) - ch.HR_CONTACT_COOLDOWN_SEC - 1
        later = await sent_by(lambda: ch.send_hr_contact_async("919999000333", state, language))
        assert len(later) == 1, "after the cooldown it goes out again"
    print("OK 1: HR number sent in English / Hinglish / Hindi, once per cooldown, follow-ups cleared, not escalated")


# ── 2. Every platform: the extractor flag stops the sales reply and sends the number ──────────────
class NoLLM:
    async def ainvoke(self, messages):
        raise AssertionError("the sales reply LLM must be skipped for an HR matter")


async def part2():
    ch._get_reply_llm = lambda: NoLLM()

    async def classifier(text, state=None, history=None):
        return {**ic._empty_flags(), "detected_language": "English", "wants_hr": "teach" in text}

    async def get_state(phone):
        return STORE.setdefault(phone, {"phone": phone, "course": "kathak", "language": "English"})

    async def put_state(phone, state):
        STORE[phone] = state

    ic.extract_intent_and_state_changes = classifier
    ch.get_user_state_async, ch.save_user_state_async = get_state, put_state

    for phone in ("919999000333", "ig_1001", "fb_2002"):  # WhatsApp, Instagram, Facebook
        STORE.clear()
        out = await sent_by(lambda: ch._handle_conversation_turn_unlocked(phone, "I want to teach dance at your academy"))
        assert len(out) == 1 and HR in out[0], (phone, out)
        st = STORE[phone]
        assert not st.get("is_escalated") and st["next_followup_due_at"] is None, st
        assert st["_last_turn"]["wants_hr"] is True
        out2 = await sent_by(lambda: ch._handle_conversation_turn_unlocked(phone, "I want to teach, please reply"))
        assert out2 == [], (phone, "second HR message inside the cooldown is not answered with the number again")
    print("OK 2: WhatsApp / Instagram / Facebook turns send the HR number once, skip the sales reply, never escalate")


# ── 3. Instagram / Facebook gate: "hr" is never a sales-agent handoff or an ignore ───────────────
async def part3():
    async def no_handoff(*a, **kw):
        raise AssertionError("a job seeker must not be handed to a sales agent")

    async def no_note(phone):
        return {}

    tasks.execute_agent_handoff_async = no_handoff
    import src.core.meta_loader as meta_loader
    meta_loader.get_commenter_note_async = no_note

    async def hr_intent(text, history, state, has_course, ad_click=False):
        return "hr", "Hinglish"

    tasks._meta_dm_intent = hr_intent
    for mode in ("on", "log"):
        SENT.clear()
        got = await tasks._meta_gate("ig_1001", "job chahiye", [], {"language": "English"}, mode, False, time.time(), {})
        assert got is None and not SENT, (mode, got, SENT)  # on to the AI path, whose extractor + DM check decide
    print("OK 3: an Instagram / Facebook \"hr\" message is not handed to a sales agent or ignored: the AI path decides")


# ── 4. HR only when the extractor AND the DM check agree; a failing model never invents an HR matter ─
async def part4():
    class Returns:
        def __init__(self, content): self.content = content
        async def ainvoke(self, messages): return SimpleNamespace(content=self.content)

    class Dead:
        async def ainvoke(self, messages): raise RuntimeError("AI down")

    real_dm = ic.classify_dm_async
    for dm_intent, extractor_says, want in (("hr", True, True), ("course", True, False), ("team", True, False),
                                            ("hr", False, False)):
        async def fake_dm(text, history=None, stage="", intent=dm_intent): return intent, ""
        ic.classify_dm_async = fake_dm
        ic._get_classifier_llm = lambda v=extractor_says: Returns(json.dumps({"wants_hr": v}))
        got = (await REAL_EXTRACT("I want a job", {"course": "kathak"}, []))["wants_hr"]
        assert got is want, (dm_intent, extractor_says, got)
    ic.classify_dm_async = real_dm
    for llm, want in ((Returns(json.dumps({"wants_hr": "no"})), False), (Returns(json.dumps({})), False), (Dead(), False)):
        ic._get_classifier_llm = lambda llm=llm: llm
        got = (await REAL_EXTRACT("I want a job", {"course": "kathak"}, []))["wants_hr"]
        assert got is want, (type(llm).__name__, got, want)
    for prompt in (ic.EXTRACTOR_SYSTEM_PROMPT, ic.EXTRACTOR_SYSTEM_PROMPT_COMPACT):
        assert "wants_hr" in prompt and "wanting to learn is never hr" in prompt.lower()
    assert "hr" in ic.DM_INTENTS and '"hr"' in ic._DM_INTENT_PROMPT and "teach for us" not in ic._DM_INTENT_PROMPT
    print("OK 4: HR needs the extractor AND the DM check to agree; a model failure never sends the HR number")


async def main():
    await part1()
    await part2()
    await part3()
    await part4()


asyncio.run(main())
print("OK: job / teaching / HR matters get the HR number on WhatsApp, Instagram and Facebook, once an hour, and nothing else changes")
