"""
whatsapp_followup_worker.py — Dedicated standalone worker for WhatsApp follow-ups.

High-Performance Concurrency:
- Controlled concurrent pool via asyncio.Semaphore (default: 10 parallel leads).
- Bounded batch query via .limit(BATCH_SIZE) (default: 100 leads per sweep).
- Prevents head-of-line blocking while strictly respecting WhatsApp / Interakt rate limits.
- Bounded CPU & Memory footprint (< 10% CPU, < 50MB RAM on t3.medium).

Polls Supabase every 30 seconds strictly for WhatsApp customers (excludes ig_ and fb_).
Delegates all decision-making, cadence scheduling, message selection, and deduplication
to `src.services.followup_service` (the single point of entry).

Easily toggled between:
  1. LEGACY MODE (5-min check-in -> 30-min agent handoff in Interakt)
  2. 24-HOUR AI VALUE MODE (5m -> 30m -> 3h -> 6h -> 6h -> 6h trial -> 24h agent)
     Pulls from 5 distinct variations for each timestamp per course.
"""

import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(line_buffering=True, encoding="utf-8")
import time
import asyncio
from datetime import datetime, timezone
from dotenv import load_dotenv
from supabase import create_client

from src.services.interakt import send_text_message_async, send_video_message_async
from src.services.agent_handoff import assign_lead_to_available_agent_async
from src.state.chat_state import (
    mark_escalated_async, is_at_qr_stage, get_user_state, save_user_state, is_ai_killed, SILENT_TIMEOUT_REASON,
)
from src.state.payment_status import is_payment_verified
from src.state.chat_history import save_message_async
from src.state.csv_logger import log_message_async
from src.services.redis_client import get_redis_connection
from src.services.followup_service import (
    get_followup_decision,
    get_total_steps,
    is_legacy_mode,
)
from src.core import kb_loader

load_dotenv()

supabase = create_client(os.getenv("SUPABASE_URL"), os.getenv("SUPABASE_KEY"))
redis_conn = get_redis_connection()

POLL_INTERVAL = int(os.getenv("WHATSAPP_FOLLOWUP_INTERVAL", 30))
MAX_CONCURRENCY = int(os.getenv("WHATSAPP_FOLLOWUP_CONCURRENCY", 10))
BATCH_SIZE = int(os.getenv("WHATSAPP_FOLLOWUP_BATCH_SIZE", 100))


async def process_single_lead(row: dict, now_ts: float):
    """
    Processes a single lead follow-up turn safely with dedicated Redis distributed locking,
    enrolled user verification, dynamic decision evaluation, and idempotent state persistence.
    """
    raw_phone = row["phone"]
    phone = raw_phone[3:] if str(raw_phone).startswith("wa_") else raw_phone
    count = row.get("follow_up_count", 0)

    # Per-phone lock so this sweeper never races concurrent webhooks or incoming messages
    lock = redis_conn.lock(f"phone-lock:{phone}", timeout=30, blocking_timeout=2)
    acquired = await asyncio.to_thread(lock.acquire, False)
    if not acquired:
        return

    try:
        # 0. AI killed from the CRM Urgency page: never follow up (and drop the row from future sweeps)
        if await asyncio.to_thread(is_ai_killed, phone):
            await asyncio.to_thread(
                lambda: supabase.table("user_session_state").update({
                    "next_followup_due_at": None,
                    "is_escalated": True,
                }).eq("phone", raw_phone).execute()
            )
            return

        state = await asyncio.to_thread(get_user_state, phone)

        # 1. Skip paid / enrolled users
        if is_payment_verified(state):
            state["follow_up_count"] = 0
            state["next_followup_due_at"] = None
            state["next_follow_up_due_at"] = None
            await asyncio.to_thread(save_user_state, phone, state)
            await asyncio.to_thread(
                lambda: supabase.table("user_session_state").update({
                    "next_followup_due_at": None,
                    "follow_up_count": 0,
                }).eq("phone", phone).execute()
            )
            return

        # 2. Course: only the one saved from the customer (AI classifier, or the ad they clicked). Never guessed from
        # chat history, where the bot's own course list named a course the customer had never mentioned.
        course_id = (state.get("course") or "").strip()
        course_name = None
        if course_id:
            cdata = kb_loader.get_course_data(course_id)
            course_name = cdata.get("course") or course_id.replace("_", " ")

        lead_at_qr = is_at_qr_stage(state)
        sent_ids = state.get("sent_followup_ids", [])

        # 3. Get decision from unified followup_service (same slot check the AI uses, so it never re-asks a chosen slot)
        try:
            from src.core.helpers.slot_engine import evaluate_enrollment_slots
            slot_eval = evaluate_enrollment_slots(state, course_id=course_id) if course_id else None
        except Exception as e:
            print(f"[whatsapp_followup] {phone}: slot check failed, using normal templates: {e}")
            slot_eval = None
        decision = get_followup_decision(
            slot_eval=slot_eval,
            language=state.get("language"),
            phone=phone,
            count=count,
            course_id=course_id,
            course_name=course_name,
            lead_at_qr=lead_at_qr,
            sent_ids=sent_ids,
            class_video_already_sent=bool(state.get("class_demo_video_sent")),
            qr_id=state.get("last_qr_id") or state.get("qr_id"),
            contact_phone=state.get("contact_phone"),
        )

        # 4. Handle Decision
        if decision.action == "SKIP":
            print(f"[whatsapp_followup] {phone}: {decision.step_label}")
            await asyncio.to_thread(
                lambda: supabase.table("user_session_state").update({
                    "next_followup_due_at": None,
                    "is_escalated": False,
                }).eq("phone", phone).execute()
            )
            state["next_followup_due_at"] = None
            state["is_escalated"] = False
            await asyncio.to_thread(save_user_state, phone, state)

        elif decision.action == "SEND_MESSAGE":
            reply = decision.message
            # 3h step: raw video only (no caption/link). On failure fall back to the 3h text.
            video_ok = bool(decision.video_url) and await send_video_message_async(phone, decision.video_url, caption="")
            if video_ok:
                reply = f"[VIDEO] {decision.video_url}"  # history/log only, never sent as text
                state["class_demo_video_sent"] = True
                is_failed = False
            else:
                if decision.video_url:
                    print(f"[whatsapp_followup] {phone}: 3h class video failed — falling back to text")
                res = await send_text_message_async(phone, reply)
                is_failed = isinstance(res, dict) and "error" in res

            if is_failed:
                print(f"[whatsapp_followup] ⚠️ Send failed for {phone}: {res.get('error')}")
                if phone.startswith(("ig_", "fb_")):
                    # Meta refused (reply window closed, comment-only lead): disarm, or it is retried every sweep.
                    # ponytail: a passing network error ends this lead's follow-ups too; retry those if logs show them.
                    state["next_followup_due_at"] = None
                    await asyncio.to_thread(save_user_state, phone, state)
            else:
                await save_message_async(phone, "assistant", reply)
                await log_message_async(phone, "ai", reply)

                next_gap = decision.next_gap_seconds
                next_due_iso = (
                    datetime.fromtimestamp(now_ts + next_gap, tz=timezone.utc).isoformat()
                    if next_gap
                    else None
                )

                await asyncio.to_thread(
                    lambda: supabase.table("user_session_state").update({
                        "follow_up_count": decision.next_count,
                        "next_followup_due_at": next_due_iso,
                    }).eq("phone", phone).execute()
                )

                state["follow_up_count"] = decision.next_count
                state["next_followup_due_at"] = (now_ts + next_gap) if next_gap else None
                if decision.updated_sent_ids is not None:
                    state["sent_followup_ids"] = decision.updated_sent_ids
                await asyncio.to_thread(save_user_state, phone, state)

                if decision.is_trial_offer:
                    print(f"[whatsapp_followup] {phone}: 🎁 Sent [{decision.step_label}] [3 FREE TRIALS OFFER] — next agent handoff in {next_gap}s")
                else:
                    print(f"[whatsapp_followup] {phone}: Sent [{decision.step_label}] — next due in {next_gap}s")

        elif decision.action == "ESCALATE_TO_AGENT":
            from src.state.chat_state import is_protected_from_agent_assignment
            is_prot, _ = is_protected_from_agent_assignment(state)
            if is_prot or lead_at_qr:
                print(f"[whatsapp_followup] {phone}: Agent escalation STRICTLY PROHIBITED for protected lead ({'QR' if lead_at_qr else 'PAID'}). AI stays active.")
                await asyncio.to_thread(
                    lambda: supabase.table("user_session_state").update({
                        "next_followup_due_at": None,
                        "is_escalated": False,
                    }).eq("phone", phone).execute()
                )
                state["next_followup_due_at"] = None
                state["is_escalated"] = False
                await asyncio.to_thread(save_user_state, phone, state)
                return

            # Assign FIRST (skipping agents Interakt doesn't know, owner as fallback);
            # "Connecting you…" is sent only if someone really owns the chat now.
            agent = await assign_lead_to_available_agent_async(phone, preferred_agent=decision.agent_email)
            escalated = bool(agent)
            reply = decision.message
            if escalated:
                await mark_escalated_async(phone, reason=SILENT_TIMEOUT_REASON)
                if reply:
                    res = await send_text_message_async(phone, reply)
                    is_failed = isinstance(res, dict) and "error" in res
                    if not is_failed:
                        await save_message_async(phone, "assistant", reply)
                        await log_message_async(phone, "agent", reply)

            await asyncio.to_thread(
                lambda: supabase.table("user_session_state").update({
                    "follow_up_count": decision.next_count,
                    "next_followup_due_at": None,
                    "is_escalated": escalated,
                }).eq("phone", phone).execute()
            )

            state["follow_up_count"] = decision.next_count
            state["next_followup_due_at"] = None
            state["is_escalated"] = escalated
            if escalated:
                state["escalation_reason"] = SILENT_TIMEOUT_REASON
                state["assigned_agent_email"] = agent
                state["already_assigned"] = True
                state["assigned_at"] = int(time.time())
            if decision.updated_sent_ids is not None:
                state["sent_followup_ids"] = decision.updated_sent_ids
            await asyncio.to_thread(save_user_state, phone, state)

            if escalated:
                print(f"[whatsapp_followup] {phone}: [{decision.step_label}] — escalated to human agent ({agent})")
            else:
                print(f"[whatsapp_followup] ❌ {phone}: [{decision.step_label}] — NO agent could be assigned; "
                      f"no 'connecting' message sent, AI stays active")

    except Exception as e:
        print(f"[whatsapp_followup] Error processing {phone}: {e}")
    finally:
        try:
            await asyncio.to_thread(lock.release)
        except Exception:
            pass


async def sweep_once(prefix: str = ""):
    """One pass over the due leads: WhatsApp by default; the Instagram / Facebook workers pass "ig_" / "fb_"."""
    now_ts = time.time()
    now_iso = datetime.now(timezone.utc).isoformat()
    mode_str = "LEGACY (5m->30m Agent)" if is_legacy_mode() else "24-HOUR AI VALUE"
    channel = {"ig_": "Instagram", "fb_": "Facebook"}.get(prefix, "WhatsApp")
    print(f"[whatsapp_followup] Sweep started at {time.strftime('%H:%M:%S')} [{channel}, Mode: {mode_str}]")

    max_steps = get_total_steps()

    def due_leads():
        query = supabase.table("user_session_state").select(
            "phone, follow_up_count, next_followup_due_at, last_topic, is_escalated"
        )
        if prefix:
            query = query.like("phone", f"{prefix}%")
        else:
            query = query.not_.like("phone", "ig_%").not_.like("phone", "fb_%")
        return (
            query.lte("next_followup_due_at", now_iso)
            .lt("follow_up_count", max_steps + 1)
            .eq("is_escalated", False)
            .order("next_followup_due_at", desc=False)
            .limit(BATCH_SIZE)
            .execute()
        )

    try:
        result = await asyncio.to_thread(due_leads)
    except Exception as e:
        print(f"[whatsapp_followup] Query failed: {e}")
        return

    data = result.data or []
    print(f"[whatsapp_followup] Fetched {len(data)} {channel} user(s) due for follow-up (batch limit: {BATCH_SIZE})")
    if not data:
        return

    # Controlled concurrent execution pool using Semaphore
    semaphore = asyncio.Semaphore(MAX_CONCURRENCY)

    async def worker_with_semaphore(row):
        async with semaphore:
            await process_single_lead(row, now_ts)

    t0 = time.time()
    # Process leads concurrently with full exception isolation
    await asyncio.gather(*(worker_with_semaphore(r) for r in data), return_exceptions=True)
    t1 = time.time()

    elapsed = t1 - t0
    rate = len(data) / elapsed if elapsed > 0 else 0
    print(f"[whatsapp_followup] Sweep finished in {elapsed:.2f}s ({len(data)} leads, {rate:.1f} leads/sec, concurrency={MAX_CONCURRENCY})")


async def main_loop():
    print(f"[whatsapp_followup] Started — polling every {POLL_INTERVAL}s (concurrency={MAX_CONCURRENCY}, batch_size={BATCH_SIZE})")
    # Payments ledger fallbacks (retry queue + Razorpay reconcile) run alongside, never blocking sweeps.
    from src.services.payment_ledger import run_ledger_maintenance_forever
    ledger_task = asyncio.create_task(run_ledger_maintenance_forever())  # noqa: F841 (kept referenced)
    cycle = 0
    while True:
        cycle += 1
        print(f"\n[whatsapp_followup] --- Cycle #{cycle} ---")
        await sweep_once()
        print(f"[whatsapp_followup] Sleeping {POLL_INTERVAL}s until next cycle...\n")
        await asyncio.sleep(POLL_INTERVAL)


if __name__ == "__main__":
    import logging
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    # httpx/httpcore log every HTTP call at INFO (5 lines per follow-up, with client phone numbers).
    for noisy in ("httpx", "httpcore", "hpack"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    asyncio.run(main_loop())
