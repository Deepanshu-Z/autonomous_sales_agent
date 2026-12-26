"""Self-check for Face Yoga data, and for every course: follow-ups never promise a result or fake an expiring offer.
Offline: no API, no .env.
Run: python scripts/check_face_yoga_course.py
"""
import json
import os
import re

ROOT = os.path.join(os.path.dirname(__file__), "..", "data")


def load(folder):
    with open(os.path.join(ROOT, folder, "face_yoga.json"), encoding="utf-8") as f:
        return json.load(f)


course, followup = load("courses"), load("followup")
# ponytail: word list, not meaning; add a word here when a new kind of promise shows up
PROMISES = re.compile(r"\d+%(?! GST)|permanent|instant|guarantee|visible result|glow|anti.?aging|wrinkle|khatam (?!hone wala)|"
                      r"gayab|toxin|detox|side effect|100 guna|hafte mein|30 minute|sabhi age|certified", re.I)
messages = [m for stage in followup["stages"].values() for m in stage]
assert len(messages) == len({m["id"] for m in messages}) == 25
for m in messages:
    hit = PROMISES.search(m["topic"] + " " + m["message"])
    assert not hit, (m["id"], hit.group())
assert not [b for b in course["course_benefits"]["focus_areas"] if re.search(r"reduc|sculpt|boost|anti.?aging", b, re.I)]

offers = {p["offer_price"] for p in course["pricing"]["packages"]}
for m in messages:
    assert {int(x) for x in re.findall(r"₹(\d{3,})", m["message"])} <= offers, m["id"]
assert len(course["syllabus"]["topics_covered"]) == 13  # quoted in face_6h2_3
teachers = {t["name"] for t in course["teachers"]}
assert teachers == set(course["demo_videos"]) == {i for b in course["batch_timings"]["batches"] for i in b["instructors"]}
assert all(t["experience_years"] and t["qualifications"] and t["certifications"] and t["specialization"] for t in course["teachers"])

# every course: no health / result promises and no fake "offer is ending" pressure
BAD = re.compile(r"guarantee|permanent|khatam|insomnia|anxiety|calories|[0-9]+ guna|naturally|aakhri|final chance|last time|expire|wapas nahi|extend", re.I)
for name in ("yoga", "kathak", "ladies_dance", "fitness", "face_yoga", "ladies_english_spoken", "general"):
    with open(os.path.join(ROOT, "followup", name + ".json"), encoding="utf-8") as f:
        for m in (m for stage in json.load(f)["stages"].values() for m in stage):
            hit = BAD.search(m["topic"] + " " + m["message"])
            assert not hit, (m["id"], hit.group())
print("face yoga course checks passed")
