"""Self-check for the 2026-12-14 chat review: recordings only for Kathak and Ladies Dance, and a time named only to
point at a teacher books nothing. Offline (the classifier is faked).
Run: python scripts/check_chat_review_fixes.py
"""
import asyncio
import json
import os
import sys

os.environ["SUPABASE_URL"] = os.environ["SUPABASE_KEY"] = ""
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import src.core.intent_classifier as ic
from src.core import kb_loader

REPLY = {}


class _LLM:
    async def ainvoke(self, *a, **k):
        return type("R", (), {"content": json.dumps(REPLY)})()


ic._get_classifier_llm = lambda: _LLM()


async def booked(reference_only: bool) -> dict:
    REPLY.clear()
    REPLY.update(customer_intent="TIMING_SELECTION", selected_timing="7:00 PM to 8:00 PM", selected_teacher="Nidhi",
                 timing_period="Evening", wants_demo_video=True, time_is_reference_only=reference_only)
    text = "evening me 7-8 wali Nidhi ji ka video"
    state = {"course": "yoga", "stage": "NEW"}
    flags = await ic.extract_intent_and_state_changes(text, state=state, history=[])
    flags["_raw_text"] = text
    return ic.apply_extraction_to_state(state, flags)


async def main():
    got = kb_loader.get_course_data("")["class_recordings_by_course"]
    assert got == {"provided": ["Kathak", "Ladies Bollywood Dance"], "not_provided": ["Fitness", "Yoga", "Face Yoga", "Ladies English Spoken"]}, got
    assert "recordings are provided" not in json.dumps(kb_loader.get_global_rules())

    asked = await booked(reference_only=True)
    assert not asked.get("timing") and not asked.get("timing_period"), asked
    chose = await booked(reference_only=False)
    assert chose.get("timing") == "7:00 PM to 8:00 PM", chose


asyncio.run(main())
print("OK: recordings match the course files; asking about a teacher books no batch, choosing one does")
