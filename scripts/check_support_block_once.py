"""Self-check: a PAID / QR-sent lead gets the Customer Support numbers block at most once per cooldown, however many
times the handoff runs (the bot used to resend it as the reply to every message they typed).
Run: python scripts/check_support_block_once.py
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import src.core.lead_logger as lead_logger
import src.services.agent_handoff as ah

SENT, STORE = [], {}


async def _send(phone, msg, *a, **k): SENT.append(msg); return True
async def _noop(*a, **k): return None
async def _get(phone): return dict(STORE.get(phone) or {})
async def _save(phone, state, *a, **k): STORE[phone] = dict(state)


ah.send_text_message_async, ah.save_message_async, ah.log_message_async = _send, _noop, _noop
ah.get_user_state_async, ah.save_user_state_async = _get, _save
lead_logger.log_lead_action = lambda *a, **k: None
ALERTS, TEAM_UP = [], [False]


async def _alert(phone, reason, *a, **k):  # never the real Telegram group
    if TEAM_UP[0]:
        ALERTS.append(reason)
    return TEAM_UP[0]


ah.alert_team_async = _alert


async def main():
    for kind, state in (("QR_SENT", {"qr_code_sent": True}), ("PAID", {"payment_status": "PAID"})):
        SENT.clear()
        STORE["9"] = dict(state)
        for _ in range(3):
            await ah.execute_agent_handoff_async("9", user_reply_text="x", escalation_reason="check")
        assert len(SENT) == 1 and "88260 57446" in SENT[0], (kind, len(SENT))  # once, with the numbers
        STORE["9"]["support_contacts_sent_at"] -= ah.SUPPORT_BLOCK_COOLDOWN_SEC + 1  # cooldown over: allowed again
        await ah.execute_agent_handoff_async("9", user_reply_text="x", escalation_reason="check")
        assert len(SENT) == 2, (kind, len(SENT))

    # Still asking after the numbers ("nobody picks up"): the team is told and the customer hears so, once.
    TEAM_UP[0] = True
    SENT.clear()
    STORE["9"] = {"qr_code_sent": True}
    for _ in range(4):
        await ah.execute_agent_handoff_async("9", user_reply_text="x", escalation_reason="nobody picks up")
    assert len(SENT) == 2 and len(ALERTS) == 1 and "team" in SENT[1], (SENT, ALERTS)


asyncio.run(main())
print("OK: support numbers once per cooldown; a repeat request alerts the team once instead of silence")
