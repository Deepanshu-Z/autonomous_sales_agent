"""Self-check for the Fitness course data (data/courses/fitness.json, data/followup/fitness.json).
Offline: no API, no .env. The catalog switch is flipped in memory only, so the real engines read the new file.
Run: python scripts/check_fitness_course.py
"""
import os
import sys

os.environ["SUPABASE_URL"] = os.environ["SUPABASE_KEY"] = ""
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from src.core import kb_loader, pricing_engine as pe
from src.services import followup_service as fs

for c in kb_loader.get_course_catalog():
    if c["id"] == "fitness":
        c["has_full_kb"] = True  # in memory only

data = kb_loader.get_course_data("fitness")
GST = data["pricing"]["gst_percentage"]
assert GST == 5 and kb_loader.get_catalog_entry("fitness")["gst_percentage"] == GST

# prices: list - discount = offer; offer + 5% GST = total (discounts as given with the CFIT coupons)
for dur, base, off, code in [("1 Month", 500, 300, "CFIT300"), ("3 Months", 1200, 600, "CFIT600"),
                             ("6 Months", 2100, 900, "CFIT900"), ("1 Year", 3500, 1000, "CFIT1000")]:
    p = pe.get_package_by_duration("fitness", dur)
    assert p and (p["base_price"], p["offer_price"], p["coupon_code"]) == (base, off, code), dur
    assert p["gst_on_offer"] == off * GST // 100 and p["total_with_gst_offer"] == off + p["gst_on_offer"], dur
    assert pe.calculate_exact_fee("fitness", dur), dur
assert pe.get_package_by_duration("fitness", "5 years") is None  # the 5-year plan was dropped

# batches: 8 Mon-Fri one-hour slots, each parsed by the real schedule code, each teacher listed
from src.core.helpers.schedule_engine import _batch_bounds
batches = data["batch_timings"]["batches"]
assert len(batches) == data["batch_timings"]["total_batches"] == 8
for b in batches:
    s, e = _batch_bounds(b)
    assert e - s == 60 and b["days"] == "Monday to Friday", b
    assert b["instructors"][0] in {t["name"] for t in data["teachers"]}, b
    assert pe.is_teacher_in_course("fitness", b["instructors"][0])
assert sorted(b["time_12h"] for b in batches if "Lokesh" in b["instructors"]) == [
    "4:00 PM to 5:00 PM", "5:00 PM to 6:00 PM", "6:00 PM to 7:00 PM", "7:00 PM to 8:00 PM"]
assert not pe.find_matching_batches("fitness", "8 PM")  # no 8-9 PM batch

# follow-ups: the worker finds the fitness file, 5 stages x 5 messages, unique ids, nothing that is not offered
assert fs._normalize_course_key("fitness") == "fitness" and fs._normalize_course_key("Fitness, Zumba & Aerobics") == "fitness"
seen = set()
for step in range(1, 6):
    for m in fs.load_course_json("fitness")["stages"][fs.STAGE_KEYS[step]]:
        assert m["id"].startswith("fit_") and m["id"] not in seen
        seen.add(m["id"])
        low = m["message"].lower()
        assert not any(w in low for w in ("cfit", "coupon", "recording", "zumba", "certificate", "guarantee")), m["id"]
    assert fs.get_variation_for_stage("fitness", step, [])["id"].startswith("fit_")
assert len(seen) == 25
print("fitness course checks passed")
