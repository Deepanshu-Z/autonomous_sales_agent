"""Fill user_session_state.qr_generated_at for older leads from Razorpay (the QR's real creation time).
Only reads unless --apply is given. Only touches that one column, and only where it is still empty.
Run:  python scripts/backfill_qr_generated_at.py --limit 5     (preview a few)
      python scripts/backfill_qr_generated_at.py --apply       (write all; add the column in Supabase first)
"""
import argparse
import os
import sys
import time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from src.services.razorpay_service import fetch_qr_code
from src.services.supabase_client import supabase

IST = timezone(timedelta(hours=5, minutes=30))

args = argparse.ArgumentParser(description=__doc__)
args.add_argument("--apply", action="store_true", help="write to Supabase (default: preview only)")
args.add_argument("--limit", type=int, default=0, help="stop after this many leads")
args = args.parse_args()
if supabase is None:
    sys.exit("SUPABASE_URL / SUPABASE_KEY not set")


def leads(has_column):
    rows, start = [], 0
    while True:
        query = supabase.table("user_session_state").select("phone, qr_id, qr_sent_at").like("qr_id", "qr_%")
        if has_column:
            query = query.is_("qr_generated_at", "null")
        batch = query.order("phone").range(start, start + 999).execute().data
        rows += batch
        if len(batch) < 1000:
            return rows
        start += 1000


try:
    todo = leads(has_column=True)
except Exception as exc:
    if "qr_generated_at" not in str(exc):
        raise
    if args.apply:
        sys.exit("Column qr_generated_at does not exist yet: add it in Supabase first.")
    print("Note: column qr_generated_at does not exist yet; previewing all leads with a QR.")
    todo = leads(has_column=False)

todo = todo[: args.limit or None]
print(f"{'WRITING' if args.apply else 'PREVIEW (nothing is written)'}: {len(todo)} leads")


def ist(value):
    return value.astimezone(IST).strftime("%d %b %Y %H:%M:%S IST")


done = failed = 0
for row in todo:
    try:
        created = fetch_qr_code(row["qr_id"])["created_at"]
        generated = datetime.fromtimestamp(created, timezone.utc)
        if args.apply:
            (supabase.table("user_session_state").update({"qr_generated_at": generated.isoformat()})
             .eq("phone", row["phone"]).eq("qr_id", row["qr_id"]).execute())
        else:
            sent = row.get("qr_sent_at")
            print(f"  ...{row['phone'][-4:]} {row['qr_id']}  generated {ist(generated)}  |  first sent "
                  f"{ist(datetime.fromisoformat(sent.replace('Z', '+00:00'))) if sent else '-'}")
        done += 1
    except Exception as exc:
        failed += 1
        print(f"  skipped ...{row['phone'][-4:]} {row['qr_id']}: {str(exc)[:120]}")
    if args.apply and (done + failed) % 50 == 0:
        print(f"  {done + failed}/{len(todo)}")
    time.sleep(0.2)  # stay well under Razorpay's rate limit
print(f"{'updated' if args.apply else 'read'}: {done} | skipped: {failed}")
