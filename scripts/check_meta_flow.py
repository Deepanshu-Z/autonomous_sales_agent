"""Self-check: an Instagram/Facebook comment gets ONE public reply and nothing else (no private DM),
and every IG/FB DM is answered, even one from an unregistered ad. Offline: no LLM, Meta or Supabase calls.
Run: python scripts/check_meta_flow.py
"""
import asyncio
import os
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from src.api import meta_routes
from src.core import meta_loader
from src.services import meta_client
from src.workers import tasks

sent = []


async def _record(endpoint, payload, channel=None):
    sent.append((endpoint, payload))
    return {"id": "ok"}


async def _actions(*a, **k):
    # Even if the model still returns a private_dm, it must not be sent.
    return {"should_reply": True, "public_reply": "DM us for details", "private_dm": "must not be sent"}


meta_client._meta_post = _record
meta_routes.evaluate_and_generate_comment_actions_async = _actions
meta_routes.get_random_delay = lambda: 0

for channel, endpoint in (("instagram", "c1/replies"), ("facebook", "c1/comments")):
    sent.clear()
    asyncio.run(meta_routes._handle_comment_async({"course": "yoga"}, "c1", "u1", "asha", "p1", "fees?", channel))
    assert sent == [(endpoint, {"message": "DM us for details"})], sent

# Fallback replies (used when the LLM fails) must not claim we already messaged the commenter.
old = set(meta_loader.get_meta_config()["_private_dm_off_public_replies"])
for post in meta_loader.get_meta_config()["posts"]:
    assert post["public_replies"] and not old & set(post["public_replies"]), post["post_id"]

tasks.get_user_state = lambda phone: {}  # a first-time sender
os.environ["TEST_MODE"], os.environ["ALLOWED_TEST_NUMBERS"] = "False", ""
ad = {"ad_id": "999999999"}  # not registered
for phone in ("ig_1", "fb_1"):
    for referral in (None, {}, ad, {"ref": "some-link"}):
        assert tasks.check_target_ad("hi", referral, phone)[0], (phone, referral)
assert not tasks.check_target_ad("hi", ad, "919999000555")[0], "WhatsApp ad filter must be unchanged"

print("OK: comments get a public reply only; all IG/FB DMs are answered; WhatsApp filter unchanged")
