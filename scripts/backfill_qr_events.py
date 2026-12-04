"""Fill qr_events (CRM dashboard "QR Generated") with every sales QR already on Razorpay.

The bot's payment reconciler keeps the table current afterwards; this is for the older QRs.

Run:  python scripts/backfill_qr_events.py           (preview, writes nothing)
      python scripts/backfill_qr_events.py --apply   (write; run CRM supabase/dashboard_stats.sql first)
"""
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from dotenv import load_dotenv

load_dotenv()

from src.services.payment_ledger import (
    is_ledger_enabled, iter_sales_qr_codes, qr_event_rows, record_qr_events_sync,
)
from src.services.razorpay_service import get_razorpay_client

SINCE = datetime(2026, 9, 1, tzinfo=timezone.utc)  # before the bot's first message

if not is_ledger_enabled():
    sys.exit("Razorpay TEST keys are set: nothing to record.")

qrs = list(iter_sales_qr_codes(get_razorpay_client(), int(SINCE.timestamp())))
rows = qr_event_rows(qrs)
print(f"{len(qrs)} sales QRs on Razorpay since {SINCE:%d %b %Y}; {len(rows)} have a lead number.")
if rows:
    print(f"First {min(r['created_at'] for r in rows)[:10]}, latest {max(r['created_at'] for r in rows)[:10]} (UTC).")
if "--apply" in sys.argv:
    print(f"Saved {record_qr_events_sync(qrs)} rows to qr_events.")
else:
    print("Preview only. Run again with --apply to save.")
