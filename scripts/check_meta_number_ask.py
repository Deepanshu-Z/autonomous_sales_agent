"""Self-check: an unpaid Instagram / Facebook QR lead is asked for their mobile number, and it is kept for counsellors.

  * The final QR reminder asks for the number: once per person, never when we have it, WhatsApp unchanged.
  * A typed number is saved before payment (our own support numbers never are); a bare number needs no LLM,
    a message with more in it still gets an AI answer.
  * The number goes to user_session_state.contact_phone, is never wiped, and nothing is lost if the column is missing.
Offline: no LLM, Meta, Redis or Supabase calls.
Run: python scripts/check_meta_number_ask.py
"""
import asyncio
import os
import sys
from types import SimpleNamespace

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("AUTOMATION_SECRET", "x")

from src.core import conversation_handler as ch, intent_classifier, kb_loader
from src.core.helpers.contact_phone import ASK_NUMBER_ID, ask_number_for_offers, parse_mobile_number
from src.services.followup_service import get_followup_decision
from src.state import chat_state as cs

IG, WA = "ig_17841461326009878", "919999000555"
OURS = kb_loader.get_support_executives()[0]["phone"]

# ── The reminder ──────────────────────────────────────────────────────────────
def reminders(phone, qr_id="qr_A", sent=(), contact=None, language="English"):
    """The QR reminders a quiet lead gets, in order, plus what is then marked as sent."""
    out, sent = [], list(sent)
    for _ in range(4):
        d = get_followup_decision(phone=phone, count=0, course_id="kathak", course_name="Kathak", lead_at_qr=True,
                                  sent_ids=sent, qr_id=qr_id, contact_phone=contact, language=language)
        if d.action != "SEND_MESSAGE":
            break
        out.append((d.message_id, d.message))
        sent = d.updated_sent_ids
    return out, sent


got, sent = reminders(IG)
assert [i for i, _ in got] == ["qr_followup_5m", "qr_followup_30m", ASK_NUMBER_ID], got
assert "10-digit mobile number" in got[-1][1] and OURS in got[-1][1] and "extra discounts" in got[-1][1], got[-1][1]
assert reminders("fb_1")[0][-1][0] == ASK_NUMBER_ID
assert reminders(IG, "qr_B", sent)[0][-1][0] == "qr_followup_2h"          # a new QR: asked once per person only
assert reminders(IG, contact="919876543210")[0][-1][0] == "qr_followup_2h"  # we already have it
assert reminders(WA)[0][-1][0] == "qr_followup_2h"
contacts = kb_loader.format_support_executives_display()
for lang in ("English", "Hinglish", "Hindi"):
    text = ask_number_for_offers(lang, contacts)
    assert OURS in text and len(text.encode("utf-8")) <= 1000, (lang, len(text.encode("utf-8")))  # Instagram's limit

assert parse_mobile_number(f"is {OURS} your number?") is None
assert parse_mobile_number(f"I called {OURS}, mine is 9876543210") == "919876543210"

# ── The reply to a typed number ───────────────────────────────────────────────
asked_llm = []


async def classify(text, state=None, history=None):
    return {**intent_classifier._empty_flags(), "is_out_of_scope": True}  # worst case for "my number is …"


class _LLM:
    async def ainvoke(self, messages):
        asked_llm.append(messages[-1].content)
        return SimpleNamespace(content='{"reply": "Thanks, noted!", "followup": null}')


intent_classifier.extract_intent_and_state_changes = classify
ch._get_reply_llm = lambda: _LLM()


def lead(key=IG, **extra):
    return {**cs.get_default_state(key), "course": "kathak", "language": "English", **extra}


def say(state, message):
    return asyncio.run(ch.handle_incoming_message(message, state, [], "kathak"))


out = say(lead(), "98765 43210")
assert out["number_only"] and out["new_state"]["contact_phone"] == "919876543210" and not asked_llm, out
assert "+919876543210" in out["reply"], out["reply"]
assert say(out["new_state"], "8123456789")["new_state"]["contact_phone"] == "918123456789"  # a correction wins

out = say(lead(), "my number is 9876543210")
assert not out.get("number_only") and out["new_state"]["contact_phone"] == "919876543210", out
assert out["reply"] == "Thanks, noted!" and "shared their mobile number" in asked_llm[-1], (out["reply"], asked_llm)

asked_llm.clear()
out = say(lead(sent_followup_ids=[ASK_NUMBER_ID]), "98765 4321")  # one digit short, after we asked
assert out["number_only"] and "couldn't read that mobile number" in out["reply"] and not asked_llm, out
assert not out["new_state"].get("contact_phone")

assert not say(lead(), OURS)["new_state"].get("contact_phone")
assert not say(lead(WA), "9876543210")["new_state"].get("contact_phone")
earlier = lead(paid_course="yoga", contact_phone="919876543210")
assert say(earlier, "8123456789")["new_state"]["contact_phone"] == "919876543210"  # enrollment contact kept

# ── Turn handler: the fixed reply is sent, saved, and the reminders restart ───
sent_dms, store = [], {IG: lead()}


async def _get(phone):
    return store[phone]


async def _save(phone, state):
    store[phone] = state


async def _send(phone, text):
    sent_dms.append(text)


async def _noop(*a, **k):
    return None


ch.get_user_state_async, ch.save_user_state_async = _get, _save
ch.send_text_message_async, ch.save_message_async, ch.log_message_async = _send, _noop, _noop
res = asyncio.run(ch._handle_conversation_turn_unlocked(IG, "9876543210"))
assert res["status"] == "number_saved" and len(sent_dms) == 1, (res, sent_dms)
assert store[IG]["contact_phone"] == "919876543210" and store[IG]["next_followup_due_at"], store[IG]

# ── Saving for the CRM ────────────────────────────────────────────────────────
rows, missing = [], set()


class _Table:
    def __init__(self, name):
        self.row = None

    def __getattr__(self, name):
        return lambda *a, **k: self

    def upsert(self, row, **k):
        self.row = dict(row)
        return self

    def execute(self):
        if self.row is None:
            return SimpleNamespace(data=[])
        for column in missing & set(self.row):
            raise Exception(f"Could not find the '{column}' column of 'user_session_state' in the schema cache")
        rows.append(self.row)
        return SimpleNamespace(data=[])


cs.supabase = SimpleNamespace(table=_Table)
cs.redis_conn = SimpleNamespace(pipeline=lambda: SimpleNamespace(setex=lambda *a: None, execute=lambda: None))
cs.save_user_state(IG, lead(contact_phone="919876543210"))
assert rows[-1]["contact_phone"] == "919876543210" and rows[-1]["phone"] == IG, rows[-1]
cs.save_user_state(IG, lead())
assert "contact_phone" not in rows[-1], rows[-1]  # no number in memory: the saved one is left alone
missing.add("contact_phone")
cs.save_user_state(IG, lead(contact_phone="919876543210"))
assert "contact_phone" not in rows[-1] and "PHONE:919876543210" in rows[-1]["last_topic"], rows[-1]

print("OK: Instagram/Facebook leads are asked for their number once, it is saved, WhatsApp unchanged")
