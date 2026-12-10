"""
instagram_followup_worker.py — Instagram Direct Message follow-ups (phone LIKE 'ig_%').
Same cadence, messages and handoff as WhatsApp: the logic lives in whatsapp_followup_worker.py.
"""

import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import asyncio

from src.workers.whatsapp_followup_worker import sweep_once

POLL_INTERVAL = int(os.getenv("INSTAGRAM_FOLLOWUP_INTERVAL", 30))


async def main_loop():
    print(f"[instagram_followup] Started — polling every {POLL_INTERVAL}s")
    while True:
        await sweep_once("ig_")
        await asyncio.sleep(POLL_INTERVAL)


if __name__ == "__main__":
    asyncio.run(main_loop())
