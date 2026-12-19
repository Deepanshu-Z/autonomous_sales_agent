"""READ-ONLY check: is the "Connecting you..." notice really delivered, or only recorded as sent?

Part 1 (always, no network, no .env): facts read from the source code itself.
Part 2 (only with --live): SELECT-only queries on Supabase chat_history. Reads SUPABASE_URL / SUPABASE_KEY from .env.
  For every WhatsApp "Connecting you with..." message the bot saved, how long after the lead's own last message
  was it saved? WhatsApp refuses free text more than 24 h after that message, but the bot saves it as sent anyway.

Run:  venv\\Scripts\\python.exe scripts\\check_handoff_notice.py              (part 1)
      venv\\Scripts\\python.exe scripts\\check_handoff_notice.py --live 7      (part 1 + 2, last 7 days)
Nothing is written: the only Supabase call used is .select().
"""
import argparse
import ast
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
WINDOW_SEC = 24 * 3600
CLOSE_SEC = 23 * 3600
IST = timezone(timedelta(hours=5, minutes=30))
OPEN, CLOSE, CLOSED = "inside window (<23h)", "cutting close (23-24h)", "WINDOW CLOSED (>24h)"


def parse_ts(s: str) -> datetime:
    """Supabase trims trailing zeros of the fraction; make it 6 digits so fromisoformat accepts it on any Python."""
    s = s.replace("Z", "+00:00")
    m = re.match(r"(.*\.)(\d+)(.*)", s)
    return datetime.fromisoformat(m.group(1) + m.group(2)[:6].ljust(6, "0") + m.group(3) if m else s)


def bucket(gap_sec: float) -> str:
    return CLOSED if gap_sec > WINDOW_SEC else CLOSE if gap_sec > CLOSE_SEC else OPEN


# The one runnable check for the logic above: fails loudly if parsing or bucketing breaks.
assert parse_ts("2026-12-18T05:41:12.12345+00:00") == datetime(2026, 12, 18, 5, 41, 12, 123450, tzinfo=timezone.utc)
assert parse_ts("2026-12-18T05:41:12Z").tzinfo is not None
assert [bucket(s) for s in (3600, 23.5 * 3600, 25 * 3600)] == [OPEN, CLOSE, CLOSED]


def tree(rel: str) -> ast.AST:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return ast.parse(f.read())


def constant(rel: str, name: str):
    for n in ast.walk(tree(rel)):
        if isinstance(n, ast.AnnAssign) and getattr(n.target, "id", None) == name:
            return ast.literal_eval(n.value)


def discarded_sends(rel: str) -> list:
    """Lines where `await send_text_message_async(...)` is a bare statement: the answer is thrown away."""
    return [n.lineno for n in ast.walk(tree(rel)) if isinstance(n, ast.Expr) and isinstance(n.value, ast.Await)
            and isinstance(n.value.value, ast.Call) and getattr(n.value.value.func, "id", "") == "send_text_message_async"]


def code_facts():
    import httpx
    gaps = constant("src/services/followup_service.py", "GAPS_24H_SEC")
    first = next(n.args.defaults[0].value for n in ast.walk(tree("src/state/chat_state.py"))
                 if isinstance(n, ast.FunctionDef) and n.name == "arm_followup_timer")
    total = first + sum(gaps[k] for k in range(6))  # count 0 fires after `first`; steps 0..5 each add their gap
    print("1. WHEN THE 24-HOUR HAND-OVER FIRES (followup_service.py GAPS_24H_SEC + chat_state.arm_followup_timer)")
    print(f"   first check-in {first // 60} min, then gaps {[g // 60 for g in gaps.values()]} min")
    print(f"   -> hand-over {total // 3600} h {total % 3600 // 60} min after the lead's last message; "
          f"margin before the 24 h window closes: {(WINDOW_SEC - total) // 60} min\n")

    print("2. DOES ANY CALLER READ THE ANSWER OF send_text_message_async?")
    for rel in ("src/services/agent_handoff.py", "src/workers/follow_up_worker.py"):
        print(f"   {rel}: answer thrown away at lines {discarded_sends(rel)}")
    worker = "src/workers/whatsapp_followup_worker.py"
    with open(os.path.join(ROOT, worker), encoding="utf-8") as f:
        lines = [i for i, line in enumerate(f, 1) if 'isinstance(res, dict) and "error" in res' in line]
    fails = lambda res: isinstance(res, dict) and "error" in res  # copy of the worker's own test
    tests = {"Interakt 400": httpx.Response(400, text="window closed"), "Interakt 200 result:false": httpx.Response(
        200, json={"result": False, "message": "re-engagement"}), "Interakt timeout (None)": None}
    print(f"   {worker}: failure test `isinstance(res, dict) and \"error\" in res` at lines {lines}")
    for name, res in tests.items():
        print(f"      {name:28} -> worker sees failure: {fails(res)}")
    print("   (Interakt returns an httpx.Response or None, never a dict, so every row above should say False)\n")


def live(days: int):
    from dotenv import load_dotenv
    from supabase import create_client
    load_dotenv()
    db = create_client(os.getenv("SUPABASE_URL"), os.getenv("SUPABASE_KEY"))
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()

    def rows(build):  # SELECT only; PostgREST returns at most 1000 rows a call
        out, a = [], 0
        while True:
            got = build().range(a, a + 999).execute().data
            out += got
            if len(got) < 1000:
                return out
            a += 1000

    notices = rows(lambda: db.table("chat_history").select("phone, created_at, message").eq("role", "assistant")
                   .like("message", "Connecting you with%").gte("created_at", since).order("created_at"))
    wa = [r for r in notices if not r["phone"].startswith(("ig_", "fb_")) and len(re.sub(r"\D", "", r["phone"])) >= 10]
    print(f"3. LIVE: {len(notices)} 'Connecting you with...' messages saved in the last {days} days "
          f"({len(notices) - len(wa)} skipped: Instagram/Facebook have a different window rule, or no phone number)")

    table, by_day, examples = defaultdict(Counter), Counter(), []
    for r in wa:
        last10 = re.sub(r"\D", "", r["phone"])[-10:]
        last = db.table("chat_history").select("created_at").eq("role", "user").like("phone", f"%{last10}") \
            .lte("created_at", r["created_at"]).order("created_at", desc=True).limit(1).execute().data
        kind = r["message"].strip().split("\n")[0][:55]
        if not last:
            table[kind]["no customer message found"] += 1
            continue
        at = parse_ts(r["created_at"])
        gap = (at - parse_ts(last[0]["created_at"])).total_seconds()
        table[kind][bucket(gap)] += 1
        if bucket(gap) == CLOSED:
            by_day[at.astimezone(IST).date().isoformat()] += 1
            examples.append((at, r["phone"], gap / 3600))

    for kind, counts in table.items():
        print(f"\n   \"{kind}\"")
        for name, n in counts.most_common():
            print(f"      {n:5}  {name}")
    print("\n   notices saved after the window closed, per day (IST):", dict(sorted(by_day.items())) or "none")
    for at, phone, hrs in sorted(examples, reverse=True)[:10]:
        print(f"      {at.astimezone(IST):%d %b %H:%M} IST  {phone}  {hrs:.1f} h after the lead's last message")
    print("\nHow to read it: a WINDOW CLOSED row means the bot saved 'sent' after the free-text window had shut, so "
          "WhatsApp cannot have delivered it.\nTo prove it, open 2-3 of those numbers in Interakt: the notice should "
          "show as failed / not delivered.\nRows inside the window that still never arrived are the other cause "
          "(timeout / Interakt error); this script cannot see those.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--live", nargs="?", const=7, type=int, metavar="DAYS", help="also read Supabase (SELECT only)")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # the Windows console is cp1252; messages hold emoji
    code_facts()
    if args.live:
        live(args.live)
    else:
        print("(code facts only; add --live [DAYS] to read the real chat_history)")
