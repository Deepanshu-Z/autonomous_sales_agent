"""Self-check for Kids Bollywood Dance data (data/courses/kids_bollywood_dance.json).
Offline: no API, no .env.
Run: python scripts/check_kids_dance_course.py
"""
import os
import sys

os.environ["SUPABASE_URL"] = os.environ["SUPABASE_KEY"] = ""
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from src.core import kb_loader, pricing_engine as pe
from src.core.helpers.schedule_engine import (
    _batch_bounds,
    format_batch_timings_display,
    format_teacher_batch_schedule,
    get_available_timings,
)
from src.core.helpers.slot_engine import evaluate_enrollment_slots, slot_question
from src.services import followup_service as fs

entry = kb_loader.get_catalog_entry("kids_bollywood_dance")
assert entry["has_full_kb"] is True and entry["gst_percentage"] == 18

data = kb_loader.get_course_data("kids_bollywood_dance")
assert data["course_overview"]["recordings_available"] is True
assert data["course_overview"]["certificate_provided"] is False

# pricing: offer + 18% GST = total (all 4 Flash Sale packages)
for dur, off in [("1 Month", 300), ("3 Months", 600), ("6 Months", 900), ("1 Year", 1200)]:
    p = pe.get_package_by_duration("kids_bollywood_dance", dur)
    assert p and p["offer_price"] == off, dur
    assert p["gst_on_offer"] == off * 18 // 100 and p["total_with_gst_offer"] == off + p["gst_on_offer"], dur
    fee = pe.calculate_exact_fee("kids_bollywood_dance", dur)
    assert fee and fee["final_payable_amount"] == off + off * 18 // 100, dur

# batches: 3 evening slots with age_group preserved & displayed
batches = get_available_timings("kids_bollywood_dance")
assert len(batches) == data["batch_timings"]["total_batches"] == 3
for b in batches:
    s, e = _batch_bounds(b)
    assert e - s == 60 and b.get("age_group"), b
    assert pe.is_teacher_in_course("kids_bollywood_dance", b["instructors"][0])

disp = format_batch_timings_display("kids_bollywood_dance")
tmap = format_teacher_batch_schedule("kids_bollywood_dance")
for age in ("5-10 years", "2.5-5+ years", "7-13 years"):
    assert age in disp and age in tmap, age

# 5 PM has 1 teacher (auto-assigns); 6 PM has 2 age-specific batches/teachers
assert pe.get_teachers_for_slot("kids_bollywood_dance", "5 PM") == ["Gresi Gurung"]
assert pe.get_teachers_for_slot("kids_bollywood_dance", "6 PM") == ["Kanchan Sharma", "Gresi Gurung"]
assert not pe.find_matching_batches("kids_bollywood_dance", "7 PM")
assert "5 Years" not in pe.get_valid_packages("kids_bollywood_dance")

# the 6 PM teacher question shows each teacher's age group; other courses are unchanged
q = slot_question(evaluate_enrollment_slots({"course": "kids_bollywood_dance", "timing": "6:00 PM to 7:00 PM"}))
assert "Kanchan Sharma (2.5-5+ years)" in q and "Gresi Gurung (7-13 years)" in q, q


import re
assert fs._normalize_course_key("kids_bollywood_dance") == "kids_bollywood_dance"
assert fs._normalize_course_key("ladies_dance") == "ladies_dance"
kf = fs.load_course_json("kids_bollywood_dance")
BAD = re.compile(
    r"guarantee|permanent|khatam|insomnia|anxiety|calories|[0-9]+ guna|naturally|"
    r"aakhri|final chance|last time|expire|wapas nahi|extend|hurry|limited seats|"
    r"assured|100%|\bfree\b|\btrial\b|coupon|refund|certificate nahi|certified|"
    r"no certificate|weight|height|\bsmart\b|\biq\b",
    re.I,
)
# Allow the explicit transparent disclaimer "completion certificate nahi diya jaata"
seen = set()
offers = {p["offer_price"] for p in data["pricing"]["packages"]}
for step in range(1, 6):
    msgs = kf["stages"][fs.STAGE_KEYS[step]]
    assert len(msgs) == 5, step
    for m in msgs:
        assert m["id"].startswith("kids_dance_") and m["id"] not in seen
        seen.add(m["id"])
        txt = (m["topic"] + " " + m["message"]).replace("completion certificate nahi diya jaata", "")
        assert not BAD.search(txt), (m["id"], BAD.search(txt).group())
        for amt in re.findall(r"₹([\d,]{3,})", m["message"]):
            assert int(amt.replace(",", "")) in offers, (m["id"], amt)
        if "₹" in m["message"]:
            assert "GST" in m["message"], m["id"]
    assert fs.get_variation_for_stage("kids_bollywood_dance", step, [])["id"].startswith("kids_dance_")
assert len(seen) == 25

# existing courses unaffected by optional age_group pass-through
assert "Ages " not in format_batch_timings_display("ladies_dance")

print("kids bollywood dance course checks passed")
