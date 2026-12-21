"""Self-check: the 1 Week Pass pitch cannot loop. Each time a lead raises the trial / pass ("is the trial paid?", "even trial
is paid?") the stage in state moves on: 1 = pitch with the reason a single class is not enough, 2 = pushback: fresh words and
the one new reason, 3+ = stop pitching and send no follow-up question. The wording stays the model's own; only the stage is
fixed. Whether "even trial is paid?" is read as a trial request is the classifier's call (by meaning, any language).
Offline: every credential is blanked before src is imported; classifier and reply model are fakes.
Run: python scripts/check_pass_pushback.py
"""
import asyncio
import os
import sys
from types import SimpleNamespace

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

# Before any src import: .env points at the live services. load_dotenv never overrides what is already set.
for _key in ("SUPABASE_URL", "SUPABASE_KEY", "REDIS_URL", "UPSTASH_REDIS_REST_URL", "UPSTASH_REDIS_REST_TOKEN",
             "OPENROUTER_API_KEY"):
    os.environ[_key] = ""
os.environ["OPENAI_API_KEY"] = "offline-check"

from src.core import conversation_handler as ch, intent_classifier as ic
from src.core.pricing_engine import WEEK_PASS, WEEK_PASS_PRICE, apply_week_pass
from src.core.prompt import format_system_prompt

# One phrase from each stage's instruction (prompt._pass_stage); the stages must never share one.
FIRST, PUSHBACK, STOP = "give the reason in one short line", "ONE reason they have not heard yet", "MUST be null"

SEEN, FLAGS = [], {}


async def fake_classifier(text, state=None, history=None):
    return {**ic._empty_flags(), "detected_language": "English", **FLAGS}


class FakeLLM:
    async def ainvoke(self, messages):
        SEEN.append(" ".join(str(getattr(m, "content", m)) for m in messages))
        return SimpleNamespace(content='{"reply": "ok", "followup": null}')


async def fake_ok(*a, **k):
    return True


async def fake_translate(text, language):
    return text


ic.extract_intent_and_state_changes = fake_classifier
ch._get_reply_llm = lambda: FakeLLM()
ch.send_text_message_async = ch.save_message_async = ch.log_message_async = fake_ok
ch._in_customer_language = fake_translate


def turn(state, **flags):
    FLAGS.clear()
    FLAGS.update(flags)
    SEEN.clear()
    out = asyncio.run(ch.handle_incoming_message("even trial is paid?", dict(state), []))["new_state"]
    assert len(SEEN) == 1, "one reply-model call per turn"
    return out, SEEN[0]


def stages(prompt):
    return tuple(marker in prompt for marker in (FIRST, PUSHBACK, STOP))


# ── 1. The handler: every trial / pass turn moves the stage on, and only that stage's wording is in the prompt ──
state = {"phone": "919999000444", "course": "yoga", "language": "English"}
for n, want in ((1, (True, False, False)), (2, (False, True, False)), (3, (False, False, True)), (4, (False, False, True))):
    state, prompt = turn(state, wants_trial=True, customer_intent="QUESTION")
    assert state["pass_pushes"] == n and state["package"] == WEEK_PASS, (n, state.get("pass_pushes"), state.get("package"))
    assert stages(prompt) == want, (n, stages(prompt))
    assert "NEVER imply it is free" in prompt or n > 1, "the first pitch is honest that the pass is paid"
    assert "never invent a discount or a free offer" in prompt or n != 2, "the pushback never promises anything free"

# A turn that does not raise the trial / pass leaves the stage alone and does not re-pitch.
after, prompt = turn(state, customer_intent="QUESTION")
assert after["pass_pushes"] == 4 and stages(prompt) == (False, False, False) and "Do NOT re-pitch" in prompt

# ── 2. A lead who chooses a regular package drops the pass, so a later trial question starts at stage 1 again ──
chose = {"course": "yoga", "pass_interest": True, "package": "3 Months", "pass_pushes": 3}
apply_week_pass(chose, {})
assert chose["pass_pushes"] == 0 and chose["pass_interest"] is False, chose

# ── 3. The facts in the stage text follow the course and the price constant (Kathak is 2 classes, not 5) ──────
for course, classes in (("kathak", "2 live classes"), ("yoga", "5 live classes")):
    base = {"course": course, "package": WEEK_PASS, "selected_duration": WEEK_PASS, "stage": "PACKAGE_SELECTED"}
    for pushes in (1, 2):
        prompt = format_system_prompt({**base, "pass_pushes": pushes, "_last_turn": {"wants_pass": True}})
        assert f"₹{WEEK_PASS_PRICE}" in prompt and classes in prompt, (course, pushes)

print("OK: the pass pitch moves first ask -> pushback -> stop; no loop, no follow-up question at the end")
