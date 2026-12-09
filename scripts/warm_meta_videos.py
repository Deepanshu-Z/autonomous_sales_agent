"""Preload every Cloudinary video in data/ to Meta (Instagram + Facebook) and cache the attachment ids in Redis,
so no customer waits 10-25 s for the first send of a video. Safe to re-run: cached videos are skipped.
Run it on the server after each deploy and whenever a video URL changes:
    python scripts/warm_meta_videos.py            # upload + cache (uses the .env Meta tokens and Redis)
    python scripts/warm_meta_videos.py --dry-run  # only list the videos it would upload
"""
import asyncio
import glob
import json
import os
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
from src.services.interakt import _ensure_whatsapp_compatible_video_url
from src.services.meta_client import upload_attachment_async


def video_urls(node):
    """Every Cloudinary .mp4 URL inside a parsed JSON value."""
    if isinstance(node, str):
        if node.startswith("https://res.cloudinary.com/") and node.split("?")[0].endswith(".mp4"):
            yield node
    elif isinstance(node, dict):
        for v in node.values():
            yield from video_urls(v)
    elif isinstance(node, list):
        for v in node:
            yield from video_urls(v)


def configured_videos() -> list:
    """The URLs exactly as the sender uses them: send_video_message_async rewrites them before the Meta call."""
    urls = set()
    for path in glob.glob(os.path.join(ROOT, "data", "**", "*.json"), recursive=True):
        try:
            with open(path, encoding="utf-8") as f:
                urls.update(_ensure_whatsapp_compatible_video_url(u) for u in video_urls(json.load(f)))
        except Exception as e:
            print(f"skipped {os.path.relpath(path, ROOT)}: {e}")
    return sorted(urls)


async def main(dry_run: bool) -> int:
    urls = configured_videos()
    print(f"{len(urls)} video(s) found in data/")
    if dry_run:
        for u in urls:
            print("  ", u)
        return 0
    jobs = [(u, ch) for u in urls for ch in ("instagram", "facebook")]
    results = await asyncio.gather(*(upload_attachment_async(u, "video", ch) for u, ch in jobs))
    failed = 0
    for (u, ch), att in zip(jobs, results):
        failed += att is None
        print(f"  {'OK  ' if att else 'FAIL'} {ch:9} {u.rsplit('/', 1)[-1]}")
    print(f"done: {len(jobs) - failed}/{len(jobs)} cached")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main("--dry-run" in sys.argv)))
