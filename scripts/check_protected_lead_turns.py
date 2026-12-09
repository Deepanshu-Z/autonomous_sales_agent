"""Self-check (turn handler, no AI / WhatsApp / Redis calls): PAID and QR-sent leads are ANSWERED by the AI instead of
getting the canned Customer Support numbers block on every message. The block stays for what only a human can settle:
an explicit "agent" request and refund / legal / harassment complaints. Leads with no QR / payment keep the old handoff.
Run: python scripts/check_protected_lead_turns.py
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import src.core.conversation_handler as ch
import src.state.chat_state as cs

PHONE = "919999000444"
STORE, SENT, HANDOFFS, ENGINE_CALLS = {}, [], [], []


class _Redis:  # in-memory stand-in: the turn handler arms follow-up timers
    def __init__(s): s.d = {}
    def get(s, k): return s.d.get(k)
    def set(s, k, v, *a, **kw): s.d[k] = v; return True
    def setex(s, k, t, v): s.d[k] = v; return True
    def delete(s, *ks): [s.d.pop(k, None) for k in ks]; return 1
    def __getattr__(s, n): return lambda *a, **k: None


cs.redis_conn, cs.supabase = _Redis(), None


async def _get(phone): return dict(STORE.get(phone) or {})
async def _save(phone, state, *a, **k): STORE[phone] = dict(state)
async def _text(phone, msg, *a, **k): SENT.append(msg); return True
async def _noop(*a, **k): return None
async def _handoff(phone, *a, **k): HANDOFFS.append(k); return True


STUBS = {"get_user_state_async": _get, "save_user_state_async": _save, "send_text_message_async": _text,
         "send_image_message_async": _noop, "send_video_message_async": _noop, "save_message_async": _noop,
         "log_message_async": _noop, "execute_agent_handoff_async": _handoff, "clear_escalation_async": _noop,
         "mark_escalated": _noop, "log_lead_action": lambda *a, **k: None,
         "schedule_payment_record": lambda *a, **k: None, "schedule_email_attach": lambda *a, **k: None}
for name, fn in STUBS.items():
    if hasattr(ch, name):
        setattr(ch, name, fn)
assert ch.execute_agent_handoff_async is _handoff and ch.send_text_message_async is _text

PAID = {"phone": PHONE, "course": "kathak", "payment_status": "PAID", "stage": "ENROLLED", "is_enrolled": True}
QR_SENT = {"phone": PHONE, "course": "kathak", "qr_code_sent": True, "stage": "PAYMENT_QR_SENT"}
NO_QR = {"phone": PHONE, "course": "kathak", "stage": "ENROLL_ASKED"}
AI_REPLY = "AI-ANSWER-MARKER"


def turn(state, engine=None, **flags):
    """One customer message. `flags` = what the classifier extracted; `engine` = the refusal engine's verdict."""
    STORE[PHONE] = dict(state)
    SENT.clear(); HANDOFFS.clear(); ENGINE_CALLS.clear()

    async def fake_incoming(user_message, session_state, conversation_history, course_id=None):
        ns = dict(session_state, _last_turn={"intent": "QUESTION", **flags})
        return {"reply": AI_REPLY, "followup": None, "buttons": [], "new_state": ns}

    async def fake_engine(text, history=None, state=None):
        ENGINE_CALLS.append(text)
        assert engine is not None, "refusal engine must not run on this turn"
        return engine

    ch.handle_incoming_message, ch.evaluate_refusal_async = fake_incoming, fake_engine
    return asyncio.run(ch._handle_conversation_turn_unlocked(PHONE, "msg", []))


def said(marker): return any(marker in m for m in SENT)


# 1. PAID student asks a price question the classifier mislabels as a change request: the AI answers, no numbers block.
turn(PAID, paid_change_requested=True)
assert said(AI_REPLY) and not HANDOFFS, (SENT, HANDOFFS)

# 2. PAID student explicitly asks for a human: handoff (numbers block once, see check_support_block_once.py).
turn(PAID, requests_human_agent=True)
assert len(HANDOFFS) == 1, HANDOFFS

# 3. QR-sent lead already closed out (stage 3) types anything non-refusing: normal AI reply, engine NOT re-run.
turn({**QR_SENT, "refusal_stage": 3}, intent="QUESTION")
assert said(AI_REPLY) and not HANDOFFS and not ENGINE_CALLS, (SENT, HANDOFFS, ENGINE_CALLS)

# 4. QR-sent lead says no again: the engine's own warm reply goes out, NOT the numbers block / handoff.
GRACEFUL = {"resolution_type": "ESCALATE_TO_AGENT", "reply_message": "Bilkul, no problem! GRACEFUL-MARKER", "has_risk_or_legal": False}
turn({**QR_SENT, "refusal_stage": 2}, engine=GRACEFUL, is_disinterested=True)
assert said("GRACEFUL-MARKER") and not HANDOFFS, (SENT, HANDOFFS)
assert STORE[PHONE].get("refusal_stage") == 3

# 5. Refund / legal complaint from a PAID or QR-sent lead: only a human can settle it, so the numbers block (handoff).
RISK = {**GRACEFUL, "has_risk_or_legal": True, "reply_message": "A specialist will call you"}
for lead in (PAID, QR_SENT):
    turn({**lead, "refusal_stage": 0}, engine=RISK, is_complaint_or_refund=True)
    assert len(HANDOFFS) == 1 and HANDOFFS[0].get("user_reply_text") is None and not said("specialist"), (SENT, HANDOFFS)

# 6. A lead with no QR / payment keeps the old behaviour: handoff with the escalation notice.
turn({**NO_QR, "refusal_stage": 2}, engine=GRACEFUL, is_disinterested=True)
assert len(HANDOFFS) == 1 and HANDOFFS[0].get("user_reply_text"), HANDOFFS

# 7. The refusal engine is told no human will follow up for a QR-sent / paid lead (it used to promise "our senior
#    specialist will contact you"), and only for them: a lead with no QR / payment can still be handed to an agent.
import json  # noqa: E402
from types import SimpleNamespace  # noqa: E402
import src.core.refusal_engine as refusal  # noqa: E402

SEEN = []


class FakeLLM:
    async def ainvoke(self, messages):
        SEEN.append(messages[-1].content)
        return SimpleNamespace(content=json.dumps({"resolution_type": "NOT_A_REFUSAL"}))


refusal._refusal_llm = FakeLLM()
for lead, protected in ((QR_SENT, True), (PAID, True), (NO_QR, False)):
    SEEN.clear()
    asyncio.run(refusal.evaluate_refusal_async("Haad se jayda paise le rehe ho", history=[], state=dict(lead, refusal_stage=2)))
    assert len(SEEN) == 1, SEEN
    assert ("NO HUMAN FOLLOW-UP" in SEEN[0]) is protected, (lead.get("stage"), protected)
    assert ("88260 57446" in SEEN[0]) is protected  # the numbers it may share instead

print("OK: PAID / QR-sent leads are answered by the AI; numbers block only for an explicit agent request or a refund / legal complaint;"
      " the refusal engine never promises them a human")
