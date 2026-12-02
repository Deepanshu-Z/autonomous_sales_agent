"""Self-check: the 1 Week Pass price is written in ONE place (pricing_engine.WEEK_PASS_PRICE) and everything follows it:
the bill of every course, the AI prompts, the Meta ad-reply prompts, the Razorpay QR amount, and a QR already sent
for an older price is replaced instead of being re-sent. Offline: Razorpay and WhatsApp are stubbed.
Run: python scripts/check_week_pass_price.py   (keep passing after any future price change)
"""
import asyncio
import glob
import importlib
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from src.core import conversation_handler as ch
from src.core import meta_loader
from src.core import pricing_engine as pe
from src.core.helpers.slot_engine import evaluate_enrollment_slots
from src.core.pricing_engine import WEEK_PASS, qr_decision
from src.core.prompt import format_system_prompt

ROOT =os.path.join(os.path.dirname(__file__), "..")
PRICE = pe.WEEK_PASS_PRICE
OLD, FAKE = PRICE + 49, PRICE + 27     # an earlier price, and a price used only to prove prompts read the constant

# ── 1. Every course: the pass bill is exactly the price (GST split adds up, QR paise right) ──────────────────
for path in glob.glob(os.path.join(ROOT, "data", "courses", "*.json")):
    cid = os.path.basename(path)[:-5]
    bill = pe.calculate_exact_fee(cid, WEEK_PASS)
    assert bill and bill["total_payable"] == PRICE and bill["amount_paise"] == PRICE * 100, (cid, bill)
    assert bill["offer_price"] + bill["gst_amount"] == PRICE, (cid, bill)

# ── 2. No copy of the price typed next to "Week Pass" anywhere in the source ─────────────────────────────────
for path in glob.glob(os.path.join(ROOT, "src", "**", "*.py"), recursive=True):
    for n, line in enumerate(open(path, encoding="utf-8"), 1):
        assert not ("week pass" in line.lower() and f"₹{PRICE}" in line), f"{path}:{n} hard-codes the pass price"

# ── 3. Prompts follow the constant (change it and the prompts change with it) ────────────────────────────────
pe.WEEK_PASS_PRICE = FAKE
try:
    base = {"course": "kathak", "package": WEEK_PASS, "selected_duration": WEEK_PASS, "stage": "PACKAGE_SELECTED"}
    for st in (base, {**base, "_last_turn": {"wants_pass": True}}):      # the pitch, and the later "selected" wording
        prompt = format_system_prompt(dict(st))
        assert f"₹{FAKE}" in prompt, st
    importlib.reload(meta_loader)                                         # the Meta prompts read it at import time
    assert f"₹{FAKE}" in meta_loader._get_course_summary_str("all")
finally:
    pe.WEEK_PASS_PRICE = PRICE
    importlib.reload(meta_loader)

# ── 4. The QR carries the price; a QR sent for an older price is replaced, not re-sent ───────────────────────
STATE = {"course": "kathak", "timing": "4:00 PM to 5:00 PM", "selected_timing": "4:00 PM to 5:00 PM",
         "teacher": "Ms. Madhuri", "selected_teacher": "Ms. Madhuri", "days": "Tuesday/Thursday",
         "selected_days": "Tuesday/Thursday", "days_code": "TT", "package": WEEK_PASS, "selected_duration": WEEK_PASS,
         "stage": "PACKAGE_SELECTED", "trust_card_sent_at": 1}
created = []


async def fake_create(**kw):
    created.append(kw)
    return {"id": f"qr_{len(created)}", "image_url": f"https://rzp.io/rzp/img{len(created)}", "created_at": 1_800_000_000 + len(created)}


async def fake_ok(*a, **k):
    return True


import src.services.interakt as interakt
import src.services.qr_lead_summary as qr_summary
import src.services.razorpay_service as rzp

rzp.create_dynamic_qr_code_async = fake_create
interakt.send_image_message_async = fake_ok
ch.send_text_message_async = fake_ok
qr_summary.schedule_qr_lead_summary = lambda phone, state: None


def dispatch(state, **kw):
    return asyncio.run(ch.dispatch_payment_qr_async("919999900003", state, "kathak", WEEK_PASS, **kw))


os.environ.pop("TEST_QR_AMOUNT", None)  # .env forces every QR to Rs 1 (the imports above load it); this needs real amounts
ev = evaluate_enrollment_slots(STATE, course_id="kathak")
assert ev["is_complete"], ev
st = dict(STATE)
pe.WEEK_PASS_PRICE = OLD
assert dispatch(st) and created[-1]["amount_in_paise"] == OLD * 100 and st["payable_amount"] == OLD   # QR at the old price
assert dispatch(st, force_resend=True) and len(created) == 1                                           # same price: same QR re-sent
pe.WEEK_PASS_PRICE = PRICE                                                                             # the price changes
assert qr_decision(st, {"intent": "OTHER"}, ev) == "send"                                              # no ask needed: details changed
assert qr_decision(st, {"intent": "PAYMENT_REQUEST"}, ev) == "send"                                    # asking does not re-send the old QR
assert dispatch(st, force_resend=True) and len(created) == 2 and created[-1]["amount_in_paise"] == PRICE * 100
assert st["payable_amount"] == PRICE
assert dispatch(st) is None and len(created) == 2                                                      # now settled: sent once
assert dispatch(st, force_resend=True) and len(created) == 2                                           # asked: same QR again
db_only = {**STATE, "is_qr_sent": True, "qr_id": "qr_X", "payable_amount": float(OLD)}                 # rebuilt from Supabase
assert qr_decision(db_only, {}, ev) == "send" and qr_decision({**db_only, "payable_amount": float(PRICE)}, {}, ev) == "skip"
os.environ["TEST_QR_AMOUNT"] = "1"                                     # dev override: QRs are never the bill, so no "price change"
assert qr_decision(db_only, {}, ev) == "skip"

print("OK: the 1 Week Pass price is defined once; bills, prompts, QR amount follow it; an old-price QR is replaced")
