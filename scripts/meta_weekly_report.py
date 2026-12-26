"""Instagram / Facebook report, one row per IST day: new leads, QRs, payments, ghosting %, spam %.
Read-only (Supabase + Razorpay). Covers the last 7 complete days; today is left out because it is not finished.

Run:  python scripts/meta_weekly_report.py            (or --days 14)
      python scripts/meta_weekly_report.py --check    (offline self-check)

Lead     first ever message that day (someone who wrote before is not a new lead).
Spam     never paid / got a QR, and: asked about a job (we sent the HR number), was switched off as "auto: spam",
         only ever sent emoji, or the bot only ever saw spam / noise from them.
Non-course enquiry  not spam, no QR, only ever sent a reel / post / photo / other media, never any text.
Ghosted  none of the above, wrote once, we answered, never wrote again.
QRs and payments are counted on the day they happened, whichever day the lead arrived. Percentages are of that day's leads.
"""
import argparse
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

IST = timezone(timedelta(hours=5, minutes=30))
CHANNELS = {"ig_": "Instagram", "fb_": "Facebook"}
QR_LOOKBACK_DAYS = 30  # ponytail: a payment on a QR older than this before the window is missed; raise it if that happens


def ist_day(value):
    """IST date of a Supabase UTC timestamp or a Razorpay epoch."""
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, IST).date()
    return datetime.fromisoformat(value[:19]).replace(tzinfo=timezone.utc).astimezone(IST).date()


def classify(messages, state, has_qr, hr_digits):
    """'hiring' | 'spam' | 'non_course' | 'ghosted' | 'active' for one lead."""
    if has_qr or state.get("is_qr_sent") or "PAY:PAID" in str(state.get("last_topic") or ""):
        return "active"
    theirs = [m["message"] for m in messages if m["role"] == "user"]
    ours = [m["message"] for m in messages if m["role"] == "assistant"]
    if any(hr_digits in re.sub(r"\D", "", text) for text in ours):
        return "hiring"
    noise = int(state.get("spam_streak") or 0) + int(state.get("ignored_streak") or 0)
    if (state.get("kill_reason") == "auto: spam" or (noise and not state.get("dm_engaged"))
            or not any(c.isalnum() for text in theirs for c in text)):
        return "spam"
    if not any(re.sub(r"\[MEDIA:\w+\]", "", text).strip() for text in theirs):
        return "non_course"
    return "ghosted" if len(theirs) == 1 and ours else "active"


def build(days, messages, old_leads, states, qrs, payments, hr_digits):
    """{(channel, day): Counter}. qrs = [(lead, epoch)], payments = [(lead, epoch, rupees)]."""
    table, chats, qr_leads = defaultdict(Counter), defaultdict(list), {lead for lead, _ in qrs}
    for m in messages:
        chats[m["phone"]].append(m)
    for lead, chat in chats.items():
        first = next((m for m in chat if m["role"] == "user"), None)
        if lead in old_leads or not first or ist_day(first["created_at"]) not in days:
            continue
        cell = table[lead[:3], ist_day(first["created_at"])]
        cell["leads"] += 1
        cell[classify(chat, states.get(lead, {}), lead in qr_leads, hr_digits)] += 1
    for lead, at in qrs:
        table[lead[:3], ist_day(at)]["qrs"] += 1
    for lead, at, rupees in payments:
        table[lead[:3], ist_day(at)].update(payments=1, revenue=rupees)
    return table


def render(days, table):
    def row(label, c):
        pct = lambda n: f"{100 * n / c['leads']:.1f}% ({n})" if c["leads"] else "-"
        return (f"| {label} | {c['leads']} | {c['qrs']} | {c['payments']} | ₹{c['revenue']:,.0f} | {pct(c['non_course'])} | {pct(c['ghosted'])} "
                f"| {pct(c['spam'] + c['hiring'])} | {c['hiring']} | {c['spam']} |")

    out = [f"# Instagram + Facebook report: {days[0]:%d %b} to {days[-1]:%d %b %Y} (IST)"]
    for title, prefixes in [("Both", list(CHANNELS)), *((name, [p]) for p, name in CHANNELS.items())]:
        out += ["", f"## {title}", "",
                "| Day | Total leads | QR generated | Payments | Amount | Non-course enquiry % | Ghosting % | Spam % | of which hiring | of which spam/emoji |",
                "|---|---|---|---|---|---|---|---|---|---|"]
        total = Counter()
        for day in days:
            cell = sum((table[p, day] for p in prefixes), Counter())
            total += cell
            out.append(row(f"{day:%a %d %b}", cell))
        out.append(row("**Total**", total))
    return "\n".join(out)


def fetch_all(query):
    """Every row of a Supabase query (it returns at most 1000 at a time). `query` builds a fresh, ordered query."""
    rows = []
    while True:
        page = query().range(len(rows), len(rows) + 999).execute().data or []
        rows += page
        if len(page) < 1000:
            return rows


def main(day_count):
    from src.core.conversation_handler import HR_PHONE
    from src.services.payment_ledger import (
        MIN_REAL_PAYMENT_INR, captured_payments_for_qr, is_ledger_enabled, iter_sales_qr_codes)
    from src.services.razorpay_service import get_razorpay_client
    from src.services.supabase_client import supabase

    if supabase is None:
        sys.exit("SUPABASE_URL / SUPABASE_KEY not set: run this where the bot's .env is.")
    if not is_ledger_enabled():
        sys.exit("Razorpay TEST keys are set: payments would be fake.")

    midnight = datetime.now(IST).replace(hour=0, minute=0, second=0, microsecond=0)
    start = midnight - timedelta(days=day_count)
    days = [(start + timedelta(days=i)).date() for i in range(day_count)]
    since = start.astimezone(timezone.utc).isoformat()

    messages = []
    for prefix in CHANNELS:
        messages += fetch_all(lambda: supabase.table("chat_history").select("id, phone, role, message, created_at")
                              .like("phone", f"{prefix}%").gte("created_at", since).order("created_at").order("id"))
    leads = sorted({m["phone"] for m in messages})
    old_leads, states = set(), {}
    for i in range(0, len(leads), 100):
        chunk = leads[i:i + 100]
        old_leads |= {r["phone"] for r in fetch_all(
            lambda: supabase.table("chat_history").select("id, phone").in_("phone", chunk)
            .eq("role", "user").lt("created_at", since).order("id"))}
        states |= {r["phone"]: r for r in fetch_all(
            lambda: supabase.table("user_session_state").select("*").in_("phone", chunk).order("phone"))}

    client = get_razorpay_client()
    qrs, payments = [], []
    for qr in iter_sales_qr_codes(client, int((start - timedelta(days=QR_LOOKBACK_DAYS)).timestamp())):
        lead = str((qr.get("notes") or {}).get("phone") or "")
        if lead[:3] not in CHANNELS or (qr.get("payment_amount") or 0) < MIN_REAL_PAYMENT_INR * 100:
            continue
        qrs.append((lead, qr["created_at"]))
        payments += [(lead, p["created_at"], p["amount"] / 100) for p in captured_payments_for_qr(client, qr)]

    print(render(days, build(days, messages, old_leads, states, qrs, payments, re.sub(r"\D", "", HR_PHONE))))


def check():
    day = datetime(2026, 12, 20).date()
    at = "2026-12-19T20:00:00.12345+00:00"  # 01:30 IST on the 20th
    epoch = int(datetime(2026, 12, 19, 20, tzinfo=timezone.utc).timestamp())
    chat = lambda lead, *turns: [{"phone": lead, "role": r, "message": t, "created_at": at} for r, t in turns]
    u, a = "user", "assistant"
    messages = (
        chat("ig_ghost", (u, "Yoga fees?"), (a, "Hi")) + chat("ig_active", (u, "Hi"), (a, "Hi"), (u, "7pm"))
        + chat("ig_job", (u, "any vacancy"), (a, "HR: +91 96256 20061")) + chat("ig_emoji", (u, "🔥🔥"))
        + chat("ig_promo", (u, "follow me")) + chat("ig_killed", (u, "a"), (u, "b"))
        + chat("ig_reel", (u, "[MEDIA:ig_reel]"), (a, "x"), (u, "[MEDIA:ig_post]\n[MEDIA:ig_post]"))
        + chat("ig_reel_text", (u, "[MEDIA:ig_reel]\nfees?"), (a, "x"))
        + chat("ig_old", (u, "back again")) + chat("ig_unanswered", (u, "price?"))
        + chat("fb_buyer", (u, "Send QR"), (a, "[IMAGE]")) + chat("fb_engaged", (u, "ok"), (a, "x"), (u, "👍")))
    states = {"ig_promo": {"spam_streak": 1, "dm_engaged": False}, "ig_killed": {"kill_reason": "auto: spam"},
              "fb_engaged": {"ignored_streak": 1, "dm_engaged": True}}
    table = build([day], messages, {"ig_old"}, states, [("fb_buyer", epoch)], [("fb_buyer", epoch, 499.0)], "919625620061")
    assert table["ig_", day] == Counter(leads=9, non_course=1, ghosted=2, active=2, hiring=1, spam=3), table["ig_", day]
    assert table["fb_", day] == Counter(leads=2, active=2, qrs=1, payments=1, revenue=499), table["fb_", day]
    report = render([day], table)
    assert "| Sun 20 Dec | 11 | 1 | 1 | ₹499 | 9.1% (1) | 18.2% (2) | 36.4% (4) | 1 | 3 |" in report, report
    print(report + "\n\nAll checks passed (made-up data).")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--check", action="store_true")
    options = parser.parse_args()
    check() if options.check else main(options.days)
