"""Self-check: a payment QR is sent ONCE per set of enrollment details; it is re-sent only when the client asks
(and then it is the same open QR), and a changed package / timing / teacher gets a new one.
Razorpay and WhatsApp are stubbed: nothing is created or sent.
Run: python scripts/check_qr_resend.py
"""
import asyncio
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from src.core import conversation_handler as ch
from src.core.helpers.slot_engine import evaluate_enrollment_slots
from src.core.pricing_engine import qr_decision, qr_terms

# Kathak, Ms. Madhuri 4-5 PM, Tue/Thu, 1 Year: every detail settled.
STATE = {"course": "kathak", "timing": "4:00 PM to 5:00 PM", "selected_timing": "4:00 PM to 5:00 PM",
         "teacher": "Ms. Madhuri", "selected_teacher": "Ms. Madhuri", "days": "Tuesday/Thursday",
         "selected_days": "Tuesday/Thursday", "days_code": "TT", "package": "1 Year", "selected_duration": "1 Year",
         "stage": "PACKAGE_SELECTED", "trust_card_sent_at": 1}
ASKED = {"intent": "PAYMENT_REQUEST"}
OK = {"intent": "OTHER"}
QUESTION = {"intent": "QUESTION"}

# ── 1. The decision (pure) ────────────────────────────────────────────────────
ev = evaluate_enrollment_slots(STATE, course_id="kathak")
assert ev["is_complete"], ev
assert qr_decision(dict(STATE), OK, ev) == "send"                      # nothing sent yet
assert qr_decision(dict(STATE), ASKED, ev) == "send"                   # asked, but nothing sent yet: first QR

sent = {**STATE, "qr_code_sent": True, "last_qr_terms": qr_terms(ev)}
for turn in (OK, QUESTION, {"intent": "TIMING_SELECTION"}, {}):       # "ok", "kab se start hai", noise: never again
    assert qr_decision(sent, turn, ev) == "skip", turn
assert qr_decision(sent, ASKED, ev) == "resend"                        # the client asks again

other_pkg = {**STATE, "package": "1 Month", "selected_duration": "1 Month"}
assert qr_decision(sent, OK, evaluate_enrollment_slots(other_pkg, course_id="kathak")) == "send"   # new package: new QR
other_time = {**STATE, "timing": "5:00 PM to 6:00 PM", "selected_timing": "5:00 PM to 6:00 PM"}
assert qr_decision(sent, OK, evaluate_enrollment_slots(other_time, course_id="kathak")) == "send"  # new timing: new QR

db_only = {**STATE, "is_qr_sent": True, "qr_id": "qr_X1"}              # state rebuilt from Supabase: no Redis keys
assert qr_decision(db_only, OK, ev) == "skip" and qr_decision(db_only, ASKED, ev) == "resend"
legacy = {**STATE, "qr_code_sent": True, "last_qr_package": "1 Year"}  # sent before terms were tracked
assert qr_decision(legacy, OK, ev) == "skip"
assert qr_decision({**legacy, "last_qr_package": "1 Month"}, OK, ev) == "send"

# ── 2. The dispatcher (Razorpay + WhatsApp stubbed) ───────────────────────────
created, images = [], []


async def fake_create(**kw):
    created.append(kw)
    return {"id": f"qr_{len(created)}", "image_url": f"https://rzp.io/rzp/img{len(created)}"}


async def fake_image(phone, url, caption=None):
    images.append(url)
    return True


async def fake_text(phone, text, *a, **k):
    return True


import src.services.interakt as interakt
import src.services.qr_lead_summary as qr_summary
import src.services.razorpay_service as rzp

rzp.create_dynamic_qr_code_async = fake_create
interakt.send_image_message_async = fake_image
ch.send_text_message_async = fake_text
qr_summary.schedule_qr_lead_summary = lambda phone, state: None


def dispatch(state, **kw):
    return asyncio.run(ch.dispatch_payment_qr_async("919999900001", state, "kathak", "1 Year", **kw))


st = dict(STATE)
assert dispatch(st) and len(created) == 1 and len(images) == 1        # first QR is created and sent
assert st["last_qr_terms"] and st["stage"] == "PAYMENT_QR_SENT" and st["last_qr_close_by"] > time.time()
assert dispatch(st) is None and len(created) == 1                      # "ok" / any message: not sent again
assert dispatch(st, force_resend=True) and len(created) == 1 and images == [images[0]] * 2   # asked: SAME image, no new QR
st["last_qr_close_by"] = time.time() + 60                              # about to close: a fresh QR is made instead
assert dispatch(st, force_resend=True) and len(created) == 2
st["package"] = st["selected_duration"] = "1 Month"                    # changed package: new QR without being asked
assert asyncio.run(ch.dispatch_payment_qr_async("919999900001", st, "kathak", "1 Month")) and len(created) == 3

print("OK: QR sent once per details, re-sent only on request (same open QR), new QR when details change")
