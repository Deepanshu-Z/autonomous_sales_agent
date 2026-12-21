"""Self-check: an Instagram/Facebook comment gets ONE public reply and nothing else (no private DM),
every IG/FB DM is answered (even one from an unregistered ad), META_LOG_ONLY sends nothing, a commenter's
DM starts on the post's course, and media
sends wait long enough for Meta (videos are uploaded once, then sent by id).
Offline: no LLM, Meta, Redis or Supabase calls.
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

sent, timeouts = [], []
_real_meta_post = meta_client._meta_post
_responder = lambda endpoint, payload: {"id": "ok"}


async def _record(endpoint, payload, channel=None, timeout=None):
    sent.append((endpoint, payload))
    timeouts.append(timeout)
    return _responder(endpoint, payload)


async def _actions(*a, **k):
    # Even if the model still returns a private_dm, it must not be sent.
    return {"should_reply": True, "public_reply": "DM us for details", "private_dm": "must not be sent"}


notes = []


async def _save_note(user_key, note):
    notes.append((user_key, note))


meta_client._meta_post = _record
meta_routes.save_commenter_note_async = _save_note
meta_routes.evaluate_and_generate_comment_actions_async = _actions
meta_routes.get_random_delay = lambda: 0

for channel, endpoint in (("instagram", "c1/replies"), ("facebook", "c1/comments")):
    sent.clear()
    asyncio.run(meta_routes._handle_comment_async({"course": "yoga"}, "c1", "u1", "asha", "p1", "fees?", channel))
    assert sent == [(endpoint, {"message": "DM us for details"})], sent

# Each commenter is remembered under the same key their DM will arrive with.
assert [k for k, _ in notes] == ["ig_u1", "fb_u1"], notes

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

# META_LOG_ONLY: the same comment + DM + standby event is logged and nothing runs; with the switch off it does run.
from fastapi import BackgroundTasks
from src.state import chat_state

BODY = {"object": "instagram", "entry": [{
    "id": "PAGE1",
    "changes": [{"field": "comments", "value": {"id": "c9", "text": "fees?", "from": {"id": "u9", "username": "asha"}, "media": {"id": "m9"}}}],
    "messaging": [{"sender": {"id": "u9"}, "message": {"text": "hi"}}],
    "standby": [{"sender": {"id": "u9"}, "recipient": {"id": "PAGE1"}}],
}]}
enqueued, escalated = [], []


class _Req:
    async def json(self): return BODY


async def _enqueue(phone, text, referral=None): enqueued.append((phone, text))
async def _escalate(user_key, reason=None): escalated.append((user_key, reason))


meta_routes.add_message_to_batch_async = _enqueue
chat_state.mark_escalated_async = _escalate
os.environ["META_PAGE_ID"] = "PAGE1"


def _receive():
    sent.clear(), enqueued.clear(), escalated.clear()
    bg = BackgroundTasks()
    assert asyncio.run(meta_routes.receive_meta_webhook(_Req(), bg)) == {"status": "ok"}
    return bg


for value in ("true", "1", "YES"):
    os.environ["META_LOG_ONLY"] = value
    bg = _receive()
    assert not (bg.tasks or sent or enqueued or escalated), (value, bg.tasks, sent, enqueued, escalated)

os.environ["META_LOG_ONLY"] = "False"
bg = _receive()
assert len(bg.tasks) == 1 and enqueued == [("ig_u9", "hi")] and escalated == [("ig_u9", "meta: standby")], (bg.tasks, enqueued, escalated)

# ── media: Meta needs 9-26 s to fetch a video, so the real HTTP call must not use the 12 s default ──
import httpx
from src.services import redis_client


class _Resp:
    status_code = 200
    def json(self): return {"id": "ok"}


class _Client:
    def __init__(self): self.timeouts = []
    async def post(self, url, json=None, headers=None, timeout=None):
        self.timeouts.append(timeout)
        return _Resp()


fake_http, os.environ["META_PAGE_ACCESS_TOKEN"] = _Client(), "IGfake-token"
meta_client._get_client = lambda: fake_http
asyncio.run(_real_meta_post("me/messages", {}))
asyncio.run(_real_meta_post("me/messages", {}, timeout=meta_client.MEDIA_TIMEOUT))
assert fake_http.timeouts == [httpx.USE_CLIENT_DEFAULT, meta_client.MEDIA_TIMEOUT], fake_http.timeouts
assert meta_client.MEDIA_TIMEOUT.read >= 45, "must outlast Meta's 9-26 s video fetch"


class _Redis:
    def __init__(self): self.d = {}
    async def get(self, k): return self.d.get(k)
    async def set(self, k, v, ex=None): self.d[k] = v
    async def delete(self, k): self.d.pop(k, None)


fake_redis = _Redis()
redis_client.get_async_redis_connection = lambda: fake_redis
VIDEO = "https://res.cloudinary.com/x/video/upload/w_720,q_auto:eco,vc_h264/v1/Demo.mp4"
by_id = {"recipient": {"id": "u1"}, "message": {"attachment": {"type": "video", "payload": {"attachment_id": "att1"}}}}
by_url = {"recipient": {"id": "u1"}, "message": {"attachment": {"type": "video", "payload": {"url": VIDEO, "is_reusable": True}}}}


def send(media_type, url, channel="instagram", responder=None):
    global _responder
    _responder = responder or (lambda e, p: {"attachment_id": "att1"} if e == "me/message_attachments" else {"id": "ok"})
    sent.clear(), timeouts.clear()
    res = asyncio.run(meta_client.send_media_message_async("u1", media_type, url, channel=channel))
    return res, [e for e, _ in sent]


# first send uploads once, then sends by id; both calls get the long timeout
_, calls = send("video", VIDEO)
assert calls == ["me/message_attachments", "me/messages"] and sent[1][1] == by_id, sent
assert sent[0][1]["platform"] == "instagram" and sent[0][1]["message"]["attachment"]["payload"] == {"url": VIDEO, "is_reusable": True}
assert timeouts == [meta_client.MEDIA_TIMEOUT] * 2, timeouts
# the same video again: no upload, just the by-id send
_, calls = send("video", VIDEO)
assert calls == ["me/messages"] and sent[0][1] == by_id, sent
# Facebook has its own ids (and no "platform" field)
_, calls = send("video", VIDEO, channel="facebook")
assert calls == ["me/message_attachments", "me/messages"] and "platform" not in sent[0][1], sent
# images (per-customer payment QR) are sent directly by URL: no upload, no cache entry
IMG = "https://example.com/qr/abc.png"
_, calls = send("image", IMG)
assert calls == ["me/messages"] and sent[0][1]["message"]["attachment"]["payload"] == {"url": IMG, "is_reusable": True}, sent
assert len(fake_redis.d) == 2, fake_redis.d  # only the Instagram + Facebook video ids, nothing for the image
# the upload failing must not lose the video: it falls back to the plain URL send
fake_redis.d.clear()
_, calls = send("video", VIDEO, responder=lambda e, p: {"error": "upload failed"} if e == "me/message_attachments" else {"id": "ok"})
assert calls == ["me/message_attachments", "me/messages"] and sent[1][1] == by_url, sent
# a stale cached id: the by-id send errors, the URL send works, and the bad id is dropped for re-upload
fake_redis.d.clear()
send("video", VIDEO)
assert len(fake_redis.d) == 1
res, calls = send("video", VIDEO, responder=lambda e, p: {"error": "bad id"} if "attachment_id" in str(p) else {"id": "ok"})
assert calls == ["me/messages", "me/messages"] and sent[1][1] == by_url and res == {"id": "ok"} and not fake_redis.d, (sent, fake_redis.d)
# plain text keeps the fast default timeout
send("video", VIDEO)  # warm the cache so nothing else is pending
_responder = lambda e, p: {"id": "ok"}
sent.clear(), timeouts.clear()
asyncio.run(meta_client.send_direct_message_async("u1", "hi", channel="instagram"))
assert timeouts == [None], timeouts  # no override passed: text keeps the client's fast 12 s default

# ── post context: the caption is read once per post and used for every comment on it ──
import json
from src.core import conversation_handler

captions = {"p1": "Kathak batch with Vibha Ma'am, 5 PM", "empty": "", "event": "Lamp lighting at our event"}
caption_reads, prompts, rules = [], [], []


async def _caption(post_id, channel=None):
    caption_reads.append(post_id)
    return captions.get(post_id)  # unknown id = Meta could not be read (None)


class _LLM:
    async def ainvoke(self, messages):
        system, user = (m.content for m in messages)
        if system.startswith("You read the caption"):
            note = {"course": "", "about": "Event", "class_ad": False} if "event" in user else \
                {"course": "kathak", "about": "Class advert, Vibha Ma'am, 5 PM", "class_ad": True}
            return type("R", (), {"content": json.dumps(note)})
        prompts.append(user)
        rules.append(system)
        return type("R", (), {"content": json.dumps({"should_reply": True, "intent": "INQUIRY", "public_reply": "ok"})})


class _TtlRedis(_Redis):
    async def set(self, k, v, ex=None):
        assert ex == meta_loader.POST_NOTE_TTL_SEC
        self.d[k] = v


KATHAK = "Interactive Kathak"  # the Course Info line of the kathak data file
fake_redis = _TtlRedis()
meta_client.get_post_caption_async = _caption
conversation_handler._get_reply_llm = lambda: _LLM()


def comment(text, post_id, course="all"):
    asyncio.run(meta_loader.evaluate_and_generate_comment_actions_async(text, "asha", {"course": course}, post_id=post_id))
    return prompts[-1]


first, second = comment("timing?", "p1"), comment("fees?", "p1")
assert caption_reads == ["p1"], caption_reads  # the second comment uses the saved note
assert all("Vibha Ma'am, 5 PM" in p and KATHAK in p for p in (first, second)), (first, second)
assert KATHAK not in comment("yoga fees?", "p1")  # a course named in the comment wins
assert KATHAK not in comment("fees?", "p1", course="yoga")  # so does a course set by hand for the post
for post_id in ("empty", "unreadable"):
    assert "Post: unknown" in comment("fees?", post_id) and KATHAK not in prompts[-1], prompts[-1]
assert list(fake_redis.d) == ["meta_post_note:instagram:p1"], fake_redis.d  # nothing saved without a caption
comment("fees?", "p1")
assert "End by inviting them to DM" in rules[-1]
comment("❤️", "event")  # not a class advert: no standing DM invite
assert "End by inviting them to DM" not in rules[-1] and "not a class advert" in rules[-1], rules[-1]

# The reply is answered from all of the course data, and hands back what to carry into the DM.
actions = asyncio.run(meta_loader.evaluate_and_generate_comment_actions_async("which teachers?", "asha", {"course": "all"}, post_id="p1"))
assert (actions["course"], actions["about"]) == ("kathak", "Class advert, Vibha Ma'am, 5 PM"), actions
for detail in ("batch_timings", "teacher_batches", "syllabus", "certification_structure", "what_to_keep_ready", "GST", "refund_policy"):
    assert detail in prompts[-1], detail
for private in ("support_and_escalation", "ai_behavior_rules", "coupon_code"):
    assert private not in prompts[-1], private

# ── a commenter's DM starts on the post's course, once, and never over a choice in progress ──
fake_redis = _Redis()
state, turns, welcomes = {}, [], []


async def _get_state(phone): return state
async def _save_state(phone, new): state.update(new)
async def _turn(phone, text, history=None, start_time=None): turns.append(state.get("course"))
async def _welcome(phone, message): welcomes.append(message)


tasks.get_user_state_async, tasks.save_user_state_async = _get_state, _save_state
tasks.handle_conversation_turn_async, tasks.send_text_message_async = _turn, _welcome


def dm(note, before):
    state.clear(), state.update(before), turns.clear()
    if note:
        asyncio.run(meta_loader.save_commenter_note_async("ig_u9", note))
    asyncio.run(tasks.handle_ai_reply_async("ig_u9", "yoga fees?", []))
    return state.get("course")


note = {"course": "kathak", "about": "Class advert, 5 PM"}
assert dm(note, {}) == "kathak" and turns == ["kathak"] and not welcomes, (state, turns, welcomes)
kept = asyncio.run(meta_loader.get_commenter_note_async("ig_u9"))
assert kept == {"course": "", "about": "Class advert, 5 PM"}, kept  # course used once, post details stay
assert dm(None, {"course": "yoga", "welcome_sent": True}) == "yoga"  # they moved on: not switched back
assert dm(note, {"course": "yoga", "package": "3 Months", "welcome_sent": True}) == "yoga"

print("OK: comments get a public reply only; all IG/FB DMs are answered; WhatsApp filter unchanged; META_LOG_ONLY sends nothing; "
      "media sends use the long timeout, videos upload once then go by id; each post's caption is read once; "
      "a commenter's DM starts on the post's course")
