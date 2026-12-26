"""Self-check for Ladies English Spoken: no coupon codes, 3-day patterns, batches, fees, week-pass class count, follow-ups.
Offline: no API, no .env.
Run: python scripts/check_english_course.py
"""
import os
import sys

os.environ["SUPABASE_URL"] = os.environ["SUPABASE_KEY"] = ""
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from src.core import coupons, kb_loader, pricing_engine as pe
from src.core.helpers.schedule_engine import format_days_for_button, get_available_days_for_batch, get_day_code
from src.services import followup_service as fs

CID = "ladies_english_spoken"
assert not kb_loader.is_app_only(CID)

# this course has no coupon codes: none is invented, packages are still recognised, other courses keep theirs
assert coupons.get_all_coupon_codes(CID) == [] and coupons.format_coupon_unlock_delivery("1 Month", CID) == ""
assert "NO COUPON CODES" in coupons.build_coupon_context({}, CID) and "Coupon: *" not in coupons.build_coupon_context({}, CID)
assert [coupons.detect_package_from_text(t, CID) for t in ("3 months", "₹900", "1 year", "hello")] == ["3 Months", "6 Months", "1 Year", None]
assert "YOGA300" in coupons.get_all_coupon_codes("yoga") and "YOGA300" in coupons.build_coupon_context({}, "yoga")

for text, code in [("Mon, Wed, Fri", "MWF"), ("monday wednesday friday", "MWF"), ("som budh shukra", "MWF"),
                   ("Tue, Thu, Sat", "TTS"), ("tuesday, thursday and saturday", "TTS"), ("mangal guru shani", "TTS"),
                   ("Tue & Thu", "TT"), ("Wed & Fri", "WF"), ("Sat & Sun", "SS"), ("Mon to Fri", "MTWTF")]:
    assert get_day_code(text) == code, (text, get_day_code(text))

MWF, TTS = "Monday/Wednesday/Friday", "Tuesday/Thursday/Saturday"
for days in (MWF, TTS):
    assert get_day_code(format_days_for_button(days)) == get_day_code(days)  # button label reads back as itself
for time, teacher, days in [("12:00 PM to 1:00 PM", "Madhumita", [MWF, TTS]), ("1:00 PM to 2:00 PM", "Madhumita", [TTS]),
                            ("4:00 PM to 5:00 PM", "Garima", [MWF, TTS]), ("5:00 PM to 6:00 PM", "Garima", [MWF])]:
    assert get_available_days_for_batch(CID, time, teacher) == days, (time, teacher)

for dur, total in [("1 Month", 354), ("3 Months", 708), ("6 Months", 1062), ("1 Year", 1416)]:
    assert pe.calculate_exact_fee(CID, dur)["total_payable"] == total, dur
assert [pe.week_pass_classes(c) for c in (CID, "kathak", "yoga", "fitness", None)] == [3, 2, 5, 5, 5]

assert fs._normalize_course_key(CID) == fs._normalize_course_key("Ladies English Spoken") == CID
assert fs._normalize_course_key("ladies_dance") == "ladies_dance"
seen = set()
for step in range(1, 6):
    for m in fs.load_course_json(CID)["stages"][fs.STAGE_KEYS[step]]:
        assert m["id"].startswith("eng_") and m["id"] not in seen
        seen.add(m["id"])
        assert not any(w in m["message"].lower() for w in ("coupon", "recording", "certificate", "guarantee", "dance")), m["id"]
assert len(seen) == 25
print("english course checks passed")
