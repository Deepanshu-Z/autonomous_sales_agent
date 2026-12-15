"""Self-check: Instagram/Facebook customers give a mobile number (next to the Gmail) after paying; WhatsApp is untouched.

  * parse_mobile_number: real mobiles in any typing style, never a Gmail's digits / a UPI ref / two different numbers.
  * Hono `contact` can never be an ig_/fb_ id (shared guard in clean_phone_for_contact / stage_ai_enrollment_async).
  * Real payment fulfilment: a Meta client is asked for Gmail + number, nothing is staged or ledgered until both are
    known, a Meta-rejected confirmation DM is flagged; a WhatsApp client gets today's Gmail-only flow.
  * Real conversation handler: Gmail then number, number then Gmail, both at once, a bad number; staged once, with the
    client's own number as `contact`, ledger recorded once; WhatsApp stages with its own key.
Offline: no LLM, Razorpay, Hono, Meta, Redis or Supabase calls.
Run: python scripts/check_meta_payment_flow.py
"""
import asyncio
import contextlib
import os
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("AUTOMATION_SECRET", "x")

from src.core import conversation_handler, intent_classifier
from src.core.helpers.contact_phone import is_meta_user_key, looks_like_number_attempt, parse_mobile_number
from src.services import hono_staging_client, payment_ledger, razorpay_service
from src.state import chat_state

# ── parse_mobile_number ───────────────────────────────────────────────────────
CASES = {
    "9876543210": "919876543210",
    "98765 43210": "919876543210",
    "+91 98765-43210": "919876543210",
    "+919876543210": "919876543210",
    "09876543210": "919876543210",
    "919876543210": "919876543210",
    "mera number 9876543210 hai": "919876543210",
    "My number is 9876543210.": "919876543210",
    "९८७६५४३२१०": "919876543210",                       # Devanagari digits
    "rahul@gmail.com 9876543210": "919876543210",
    "9876543210 / 9876543210": "919876543210",           # the same number twice
    "+971 50 123 4567": "971501234567",                  # other countries need the +
    "+1 415-555-2671": "14155552671",
    "12345": None,                                       # too short
    "5 baje": None,
    "123456789012": None,                                # UPI-style reference
    "1234567890": None,                                  # Indian mobiles start 6-9
    "9999999999": None,                                  # not a real number
    "user9876543210@gmail.com": None,                    # digits inside a Gmail are not a number
    "9876543210 8123456789": None,                       # two different numbers: ambiguous
    "": None,
    "yes": None,
}
for text, want in CASES.items():
    assert parse_mobile_number(text) == want, (text, parse_mobile_number(text), want)
assert looks_like_number_attempt("123456789012") and not looks_like_number_attempt("5 baje") and not looks_like_number_attempt("hello")
assert is_meta_user_key("ig_1") and is_meta_user_key("fb_1") and not is_meta_user_key("919876543210") and not is_meta_user_key("wa_9198")

# ── Hono contact guard ────────────────────────────────────────────────────────
IGSID = "ig_17841461326009878"
assert hono_staging_client.clean_phone_for_contact(IGSID) == ""
assert hono_staging_client.clean_phone_for_contact("fb_1234567890123456") == ""
assert hono_staging_client.clean_phone_for_contact("9876543210") == "919876543210"
assert hono_staging_client.clean_phone_for_contact("wa_919876543210") == "919876543210"
for bad in (IGSID, "17841461326009878", "fb_1234567890123456"):
    res = asyncio.run(hono_staging_client.stage_ai_enrollment_async(email="a@gmail.com", contact=bad, course="Yoga"))
    assert not res["success"] and "Invalid contact" in res["error"], (bad, res)

# The channel goes to the backend as `source` ('whatsapp' | 'instagram' | 'facebook'); the real request body is checked.
from src.core.helpers.contact_phone import channel_of
assert [channel_of(k) for k in (IGSID, "fb_1", "919876543210", "wa_919876543210", None)] == \
    ["instagram", "facebook", "whatsapp", "whatsapp", "whatsapp"]
posted = []


class _Resp:
    status_code = 201

    def json(self):
        return {"data": {"action": "STAGED", "staged_id": "s1"}}


class _HonoHTTP:
    async def post(self, url, headers=None, json=None, timeout=None):
        posted.append(json)
        return _Resp()


_real_get_client = hono_staging_client.get_hono_client
hono_staging_client.get_hono_client = lambda: _HonoHTTP()
for src, want in (("instagram", "instagram"), ("facebook", "facebook"), ("whatsapp", "whatsapp"), (None, None)):
    posted.clear()
    res = asyncio.run(hono_staging_client.stage_ai_enrollment_async(
        email="a@gmail.com", contact="919876543210", course="Yoga", source=src))
    assert res["success"] and posted[0].get("source") == want and ("source" in posted[0]) == (want is not None), (src, posted)
hono_staging_client.get_hono_client = _real_get_client

# ── Payment fulfilment (real code, stores and senders faked) ─────────────────
store, sent_dms, saved_msgs, ledgered, staged_bg = {}, [], [], [], []
dm_result = [{"id": "m1"}]


@contextlib.asynccontextmanager
async def _lock(phone, timeout_seconds=30.0):
    yield


async def _get_state(phone):
    return store.setdefault(phone, chat_state.get_default_state(phone))


async def _save_state(phone, state):
    store[phone] = state


async def _send(phone, text):
    sent_dms.append((phone, text))
    return dm_result[0]


async def _save_msg(phone, role, text):
    saved_msgs.append(phone)


async def _noop(*a, **k):
    return None


razorpay_service.phone_concurrency_lock = _lock
razorpay_service.get_user_state_async = _get_state
razorpay_service.save_user_state_async = _save_state
razorpay_service.send_text_message_async = _send
razorpay_service.save_message_async = _save_msg
razorpay_service.log_message_async = _noop
razorpay_service.log_lead_action = lambda **k: None
payment_ledger.schedule_payment_record = lambda payment, qr, phone, source, **f: ledgered.append(phone)
hono_staging_client.trigger_async_staging = lambda payload, phone: staged_bg.append((payload["contact"], phone, payload["source"]))


def payment(phone, n):
    return {"event": "payment.captured", "payload": {
        "payment": {"entity": {"id": f"pay_TEST{n}", "status": "captured", "amount": 49900, "method": "upi", "created_at": 1700000000 + n,
                               "email": None, "contact": "+919000000000",  # Razorpay's own contact must never be used
                               "notes": {"phone": phone, "course_id": "yoga", "duration": "1 Month", "timing": "5:00 AM to 6:00 AM",
                                         "teacher": "Jagriti Mishra", "source": "whatsapp_sales_agent"}}},
        "qr_code": {"entity": {"id": f"qr_TEST{n}", "notes": {"phone": phone}}},
    }}


def reset():
    store.clear(); sent_dms.clear(); saved_msgs.clear(); ledgered.clear(); staged_bg.clear(); dm_result[0] = {"id": "m1"}


# Instagram client pays: asked for Gmail AND mobile number; nothing staged / ledgered; Razorpay's contact ignored.
reset()
res = asyncio.run(razorpay_service.fulfill_razorpay_payment_async(payment(IGSID, 1)))
assert res["status"] == "fulfilled", res
text = sent_dms[0][1]
assert "10-digit mobile number" in text and "Gmail ID" in text, text
assert not staged_bg and not ledgered, (staged_bg, ledgered)
assert store[IGSID]["awaiting_email_fulfillment"] is True and not store[IGSID].get("contact_phone")
assert saved_msgs == [IGSID]

# Meta rejects the DM (24h window closed): flagged, not recorded as sent.
reset()
dm_result[0] = {"error": {"message": "outside of allowed window"}}
asyncio.run(razorpay_service.fulfill_razorpay_payment_async(payment(IGSID, 2)))
assert store[IGSID]["confirmation_undelivered"] is True and not saved_msgs, (store[IGSID], saved_msgs)

# Gmail already known (earlier purchase), number not: staging waits; only the number is asked.
reset()
store[IGSID] = {**chat_state.get_default_state(IGSID), "student_email": "known@gmail.com"}
asyncio.run(razorpay_service.fulfill_razorpay_payment_async(payment(IGSID, 3)))
assert not staged_bg and "mobile number" in sent_dms[0][1] and "Gmail" not in sent_dms[0][1], sent_dms[0][1]

# Number already known (earlier purchase): staged right away with THAT number, ledgered under it.
reset()
store[IGSID] = {**chat_state.get_default_state(IGSID), "student_email": "known@gmail.com", "contact_phone": "919876543210"}
asyncio.run(razorpay_service.fulfill_razorpay_payment_async(payment(IGSID, 4)))
assert staged_bg == [("919876543210", IGSID, "instagram")] and ledgered == ["919876543210"], (staged_bg, ledgered)

# WhatsApp client: exactly today's Gmail-only message and ledger under its own number.
WA = "919999000555"
reset()
asyncio.run(razorpay_service.fulfill_razorpay_payment_async(payment(WA, 5)))
text = sent_dms[0][1]
assert "Gmail ID" in text and "mobile number" not in text and "10-digit" not in text, text
assert ledgered == [WA] and "confirmation_undelivered" not in store[WA]

# ── Conversation handler: replies after paying ───────────────────────────────
staged, attached, meta_ledger = [], [], []


async def _no_llm(text, state=None, history=None):
    return intent_classifier._empty_flags()


async def _stage(**kw):
    staged.append(kw)
    return {"success": True, "staged_id": "s1"}


intent_classifier.extract_intent_and_state_changes = _no_llm
hono_staging_client.stage_ai_enrollment_async = _stage
payment_ledger.schedule_email_attach = lambda phone, email: attached.append((phone, email))
payment_ledger.schedule_meta_payment_record = lambda qr, phone, email=None: meta_ledger.append((qr, phone, email))


def paid(key):
    return {**chat_state.get_default_state(key), "payment_status": "PAID", "stage": "ENROLLED", "is_enrolled": True, "course": "yoga",
            "language": "English", "order_id": "qr_TEST9", "payment_id": "pay_TEST9", "timing": "5:00 AM to 6:00 AM",
            "selected_timing": "5:00 AM to 6:00 AM", "selected_teacher": "Jagriti Mishra", "package": "1 Month"}


def say(state, message):
    out = asyncio.run(conversation_handler.handle_incoming_message(message, state, [], "yoga"))
    return out["reply"], out["new_state"]


def fresh():
    staged.clear(); attached.clear(); meta_ledger.clear()


# Gmail first: noted, number asked, nothing staged. Then the number: staged ONCE with the client's number; ledgered once.
fresh()
state = paid(IGSID)
reply, state = say(state, "rahul.sharma@gmail.com")
assert "rahul.sharma@gmail.com" in reply and "10-digit mobile number" in reply and reply.count("Gmail") == 1, reply  # the Gmail is not asked again
assert not staged and not meta_ledger and not state.get("contact_phone") and state["student_email"] == "rahul.sharma@gmail.com"
reply, state = say(state, "mera number 98765 43210 hai")
assert len(staged) == 1 and staged[0]["contact"] == "919876543210" and staged[0]["email"] == "rahul.sharma@gmail.com", staged
assert staged[0]["source"] == "instagram", staged
assert "Successfully Linked" in reply or "Linked" in reply, reply
assert state["contact_phone"] == "919876543210" and state["staged_enrollment"] is True
assert meta_ledger == [("qr_TEST9", "919876543210", "rahul.sharma@gmail.com")], meta_ledger

# Number first: noted, Gmail asked; then the Gmail: staged once with the number, ledger Gmail attached to that number.
fresh()
state = paid(IGSID)
reply, state = say(state, "9876543210")
assert "Mobile number noted" in reply and "Gmail ID" in reply and not staged, reply
assert meta_ledger == [("qr_TEST9", "919876543210", None)]
reply, state = say(state, "rahul.sharma@gmail.com")
assert len(staged) == 1 and staged[0]["contact"] == "919876543210", staged
assert attached == [("919876543210", "rahul.sharma@gmail.com")], attached
assert "Linked" in reply and len(meta_ledger) == 1

# Both in one message.
fresh()
reply, state = say(paid("fb_1234567890123456"), "rahul.sharma@gmail.com 9876543210")
assert len(staged) == 1 and staged[0]["contact"] == "919876543210" and "Linked" in reply, (staged, reply)
assert staged[0]["source"] == "facebook", staged
assert meta_ledger == [("qr_TEST9", "919876543210", "rahul.sharma@gmail.com")]

# Junk that looks like a number: asked to retype; nothing saved.
fresh()
reply, state = say(paid(IGSID), "123456789012")
assert "couldn't read that mobile number" in reply and not staged and not state.get("contact_phone")

# Hindi / Hinglish customers get their own language (the handler takes the language from the turn's own detection).
from src.core.helpers import contact_phone as cp
assert "note kar liya" in cp.noted("Hinglish", "email", "x@gmail.com") and "mobile number" in cp.ask_missing_details("Hinglish", True, True)
assert "नोट कर लिया" in cp.noted("Hindi", "phone", "+919876543210") and "मोबाइल नंबर" in cp.ask_missing_details("hindi", False, True)
assert all(cp.retype_number_reply(l) for l in ("English", "Hinglish", "Hindi"))

# WhatsApp: today's flow, staged with its own number as contact, no number step, no Meta ledger path.
fresh()
reply, state = say(paid(WA), "rahul.sharma@gmail.com")
assert len(staged) == 1 and staged[0]["contact"] == WA and "Linked" in reply, (staged, reply)
assert staged[0]["source"] == "whatsapp", staged
assert not meta_ledger and attached == [(WA, "rahul.sharma@gmail.com")], (meta_ledger, attached)
assert "contact_phone" not in state or not state["contact_phone"]

# The confirmation is two messages: batch details (no links, no sign-in steps), then how to join at the batch's start time.
async def _language_unclear(text, state=None, history=None):  # an email says nothing about language: the client keeps their own
    return {**intent_classifier._empty_flags(), "language_unclear": True}


intent_classifier.extract_intent_and_state_changes = _language_unclear
for lang, joined, fallback in (("English", "Join Now", "at your batch time"), ("Hinglish", "dikhai dega", "aapke batch ke time par"),
                               ("Hindi", "दिखाई देगा", "आपके बैच के समय पर")):
    for timing, shown in (("5:00 AM to 6:00 AM", "*5:00 AM*"), ("1:00 PM to 2:00 PM", "*1:00 PM*"), (None, fallback)):
        fresh()
        out = asyncio.run(conversation_handler.handle_incoming_message(
            "rahul.sharma@gmail.com", {**paid(WA), "language": lang, "timing": timing, "selected_timing": timing}, [], "yoga"))
        assert "rahul.sharma@gmail.com" in out["reply"] and "http" not in out["reply"] and "Continue with Google" not in out["reply"], out["reply"]
        assert all(w in out["followup"] for w in ("Join Now", "Google Meet", joined, shown)), (lang, timing, out["followup"])
        assert out["new_state"]["app_links_sent"] is True  # the next reply must not tack the app links on
intent_classifier.extract_intent_and_state_changes = _no_llm

# Reconciler: a paid Meta client without a number is skipped; with one it is recorded under that number.
rows = []
payment_ledger.record_payment_async = lambda row: _async_true(rows.append(row))


async def _async_true(_):
    return True


class _FakeQR:
    def all(self, opts):
        return {"items": [{"id": "qr_TEST9", "notes": {"source": "sales_agent", "phone": IGSID}, "payments_amount_received": 49900,
                           "payment_amount": 49900, "created_at": 1700000000}]}

    def fetch(self, qr_id):
        return {"id": qr_id, "notes": {"source": "sales_agent", "phone": IGSID, "course_id": "yoga", "duration": "1 Month"},
                "payments_amount_received": 49900, "payment_amount": 49900, "created_at": 1700000000}

    def fetch_all_payments(self, qr_id):
        return {"items": [{"id": "pay_TEST9", "status": "captured", "amount": 49900, "method": "upi", "created_at": 1700000001, "notes": {"course_id": "yoga"}}]}


class _FakeClient:
    qrcode = _FakeQR()


async def _no_events(*a, **k):
    return None


payment_ledger.record_qr_events_sync = lambda qrs: 0
payment_ledger._existing_payment_ids_sync = lambda ids: set()
payment_ledger.is_ledger_enabled = lambda: True
import src.state.chat_state as _cs  # noqa: E402

for contact, want in ((None, []), ("919876543210", ["919876543210"])):
    rows.clear()
    stored = paid(IGSID); stored["contact_phone"] = contact

    async def _gs(phone, _s=stored):
        return _s
    _cs.get_user_state_async = _gs
    asyncio.run(payment_ledger.reconcile_recent_payments_async(rzp_client=_FakeClient()))
    assert [r["phone"] for r in rows] == want, (contact, rows)

# The moment the number arrives: the payment on their QR is re-read from Razorpay and recorded under THAT number, with the Gmail.
razorpay_service.get_razorpay_client = lambda: _FakeClient()
rows.clear()
assert asyncio.run(payment_ledger.record_meta_payment_async("qr_TEST9", "919876543210", "rahul.sharma@gmail.com")) == 1
assert [(r["phone"], r["student_email"], r["payment_id"], r["course_id"]) for r in rows] == \
    [("919876543210", "rahul.sharma@gmail.com", "pay_TEST9", "yoga")], rows
rows.clear()
assert asyncio.run(payment_ledger.record_meta_payment_async(None, "919876543210")) == 0 and not rows  # no QR on file: nothing invented

print("OK: Instagram/Facebook payment flow (Gmail + mobile number), WhatsApp unchanged")
