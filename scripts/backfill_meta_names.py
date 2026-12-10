"""
One-off: save the names of Instagram / Facebook leads that messaged before the bot stored names.
Needs the user_session_state.lead_name column first (CRM_sales_agent/supabase/meta_leads.sql).

    venv\\Scripts\\python scripts\\backfill_meta_names.py           # dry run: how many leads have no name
    venv\\Scripts\\python scripts\\backfill_meta_names.py --apply   # look the names up and save them
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src.services.meta_client import get_lead_name_async
from src.state.chat_state import supabase


def unnamed_keys() -> list:
    keys = []
    for prefix in ("ig_", "fb_"):
        start = 0
        while True:
            rows = (supabase.table("user_session_state").select("phone").like("phone", prefix + "%")
                    .is_("lead_name", "null").order("phone").range(start, start + 999).execute().data or [])
            keys += [r["phone"] for r in rows]
            if len(rows) < 1000:
                break
            start += 1000
    return keys


async def main(apply: bool) -> None:
    keys = unnamed_keys()
    print(f"{len(keys)} Instagram / Facebook leads have no name.")
    if not apply:
        print("Dry run: nothing was looked up or saved. Add --apply to do it.")
        return
    saved = 0
    print("Looking them up. This takes several minutes; it is safe to stop, and a rerun picks up the rest.", flush=True)
    for done, key in enumerate(keys, 1):
        name = await get_lead_name_async(key)
        if name:
            supabase.table("user_session_state").update({"lead_name": name}).eq("phone", key).execute()
            saved += 1
        if done % 25 == 0:
            print(f"{done}/{len(keys)} looked up, {saved} names saved so far.", flush=True)
        await asyncio.sleep(0.2)  # stay well under Meta's rate limit
    print(f"Saved {saved} names; Meta gave none for {len(keys) - saved}.")


asyncio.run(main("--apply" in sys.argv))
