"""Self-check: Instagram / Facebook follow-ups run on the WhatsApp follow-up logic. A quiet lead gets the later
reminders instead of a 35-minute handoff, a course is named only when one is saved for the lead (never taken from the
bot's own messages), and a message Meta refuses ends the sequence instead of repeating every sweep.
Offline: fake Supabase and Redis, nothing is sent.
Run: python scripts/check_meta_followup.py
"""
import asyncio
import os
import sys
from types import SimpleNamespace

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from src.services import agent_handoff
from src.state import chat_history, chat_state as cs

# The bot's own messages list every course: that must never name one in a follow-up.
chat_history.get_recent_history = lambda *a, **k: [{"role": "assistant", "content": "We teach Kathak and Ladies Dance"}]

from src.workers import facebook_followup_worker, instagram_followup_worker
from src.workers import whatsapp_followup_worker as worker

due, queries, states, saved, sent, escalated = [], [], {}, {}, [], []
send_result = {"message_id": "m1"}


class Query:
    def __init__(self, calls):
        self.calls, self.negate = calls, ""

    @property
    def not_(self):
        self.negate = "not_"
        return self

    def __getattr__(self, name):
        def step(*args, **kwargs):
            self.calls.append((self.negate + name, *args))
            self.negate = ""
            return self
        return step

    def execute(self):
        return SimpleNamespace(data=list(due) if self.calls[0][0] == "select" else [])


def table(name):
    queries.append([])
    return Query(queries[-1])


async def send_text(phone, message):
    sent.append((phone, message))
    return send_result


async def nothing(*a, **k):
    return False


async def assign(phone, preferred_agent=None):
    return "agent@example.com"


async def escalate(phone):
    escalated.append(phone)


worker.supabase = SimpleNamespace(table=table)
worker.redis_conn = SimpleNamespace(lock=lambda *a, **k: SimpleNamespace(acquire=lambda *a: True, release=lambda: None))
worker.get_user_state = lambda phone: states[phone]
worker.save_user_state = lambda phone, state: saved.update({phone: dict(state)})
worker.is_ai_killed = lambda phone: False
worker.send_text_message_async = send_text
worker.send_video_message_async = worker.save_message_async = worker.log_message_async = nothing
worker.assign_lead_to_available_agent_async = assign
worker.mark_escalated_async = escalate
agent_handoff.get_next_agent_email = lambda: ("agent@example.com", 0)


class Stop(Exception):
    pass


async def stop(seconds):
    raise Stop


def run(module, phone, count, course=None):
    """One cycle of a worker's own loop with a single due lead; returns the text it was sent."""
    states[phone] = {**cs.get_default_state(phone), "course": course, "follow_up_count": count,
                     "next_followup_due_at": 1}
    due[:] = [{"phone": phone, "follow_up_count": count}]
    queries.clear()
    sent.clear()
    saved.clear()
    real_sleep, asyncio.sleep = asyncio.sleep, stop
    try:
        asyncio.run(module.main_loop())
    except Stop:
        pass
    finally:
        asyncio.sleep = real_sleep
    assert [p for p, _ in sent] == [phone], sent
    return sent[0][1]


# Each worker reads only its own leads, through all the follow-up steps (not just the first two).
for module, phone in ((instagram_followup_worker, "ig_1"), (facebook_followup_worker, "fb_1")):
    first = run(module, phone, 0)
    assert ("like", "phone", f"{phone[:3]}%") in queries[0], queries[0]
    assert ("lt", "follow_up_count", worker.get_total_steps() + 1) in queries[0], queries[0]
    assert "exploring our classes" in first, first  # no saved course: none is named

assert "Yoga" in run(instagram_followup_worker, "ig_2", 0, course="yoga")

# 35 minutes quiet: another reminder, not "Connecting you with our team", and the next one is scheduled.
second = run(instagram_followup_worker, "ig_3", 1, course="yoga")
assert "Connecting you" not in second and not escalated, second
assert saved["ig_3"]["follow_up_count"] == 2 and saved["ig_3"]["next_followup_due_at"], saved["ig_3"]

# Meta refuses the message: disarmed.
send_result = {"error": {"message": "outside the allowed window"}}
run(instagram_followup_worker, "ig_4", 1, course="yoga")
assert saved["ig_4"]["next_followup_due_at"] is None, saved["ig_4"]

# WhatsApp's own sweep still leaves Instagram / Facebook alone.
due[:] = []
queries.clear()
asyncio.run(worker.sweep_once())
assert ("not_like", "phone", "ig_%") in queries[0] and ("not_like", "phone", "fb_%") in queries[0], queries[0]

print("OK: IG/FB follow-ups use the WhatsApp cadence, name only a saved course, and stop when Meta refuses")
