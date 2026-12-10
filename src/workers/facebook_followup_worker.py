"""
facebook_followup_worker.py — Facebook Messenger follow-ups (phone LIKE 'fb_%').
Same cadence, messages and handoff as WhatsApp: the logic lives in whatsapp_followup_worker.py.
"""

import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import asyncio

from src.workers.whatsapp_followup_worker import sweep_once

POLL_INTERVAL = int(os.getenv("FACEBOOK_FOLLOWUP_INTERVAL", 30))


async def main_loop():
    print(f"[facebook_followup] Started — polling every {POLL_INTERVAL}s")
    while True:
        await sweep_once("fb_")
        await asyncio.sleep(POLL_INTERVAL)


if __name__ == "__main__":
    asyncio.run(main_loop())
