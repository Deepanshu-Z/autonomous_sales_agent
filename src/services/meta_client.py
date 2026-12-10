"""
meta_client.py — Reusable Meta Graph API client for Instagram & Facebook comments and DMs.
Zero hardcoding: dynamically reads token, base url, and API version.
"""

import os
import hashlib
import httpx
from typing import Optional
from dotenv import load_dotenv
from src.core.meta_loader import get_meta_settings

load_dotenv()

_async_client: httpx.AsyncClient = None

# Meta fetches the media itself before it answers: measured 9-26 s even for a 2 MB video, so the 12 s
# client default turned every video into a "failure" and the caller fell back to pasting the raw URL.
MEDIA_TIMEOUT = httpx.Timeout(60.0, connect=5.0)


def _get_client() -> httpx.AsyncClient:
    """Singleton async HTTP client with connection pooling."""
    global _async_client
    if _async_client is None or _async_client.is_closed:
        _async_client = httpx.AsyncClient(
            timeout=httpx.Timeout(12.0, connect=5.0),
            limits=httpx.Limits(max_keepalive_connections=20, max_connections=50),
        )
    return _async_client


def _token_and_base(channel: Optional[str]) -> tuple:
    """The access token and Graph host for a channel ('facebook', else Instagram). The token is "" when none is set."""
    fb_token = os.getenv("FACEBOOK_PAGE_ACCESS_TOKEN", "").strip()
    ig_token = os.getenv("META_PAGE_ACCESS_TOKEN", "").strip()

    if channel == "facebook":
        token = fb_token or ig_token
        base_url = "https://graph.facebook.com"
    else:
        token = ig_token or fb_token
        if token.startswith("IG"):
            base_url = "https://graph.instagram.com"
        else:
            base_url = "https://graph.facebook.com"

    if os.getenv("META_GRAPH_API_BASE"):
        base_url = get_meta_settings()["graph_api_base"]
    return token, base_url


async def _meta_post(endpoint: str, payload: dict, channel: Optional[str] = None, timeout=httpx.USE_CLIENT_DEFAULT) -> dict:
    """Unified POST caller for all Meta Graph API endpoints with dual token support."""
    token, base_url = _token_and_base(channel)
    if not token:
        print("[meta_client] ⚠️ Neither META_PAGE_ACCESS_TOKEN nor FACEBOOK_PAGE_ACCESS_TOKEN is configured.")
        return {"error": {"message": "Missing Meta access token"}}  # a dict = refused; a str = no answer

    url = f"{base_url}/{get_meta_settings()['graph_api_version']}/{endpoint.lstrip('/')}"

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

    try:
        client = _get_client()
        resp = await client.post(url, json=payload, headers=headers, timeout=timeout)
        data = resp.json()
        if resp.status_code >= 400:
            print(f"[meta_client] API error ({resp.status_code}) on {endpoint}: {data}")
        return data
    except Exception as e:
        print(f"[meta_client] Request failed on {endpoint}: {e}")
        return {"error": str(e)}


async def get_post_caption_async(post_id: str, channel: Optional[str] = None) -> Optional[str]:
    """The caption of one of our posts (Facebook calls it 'message'). "" when it has none, None when Meta can't be read."""
    token, base_url = _token_and_base(channel)
    if not token:
        return None
    field = "message" if channel == "facebook" else "caption"
    try:
        resp = await _get_client().get(
            f"{base_url}/{get_meta_settings()['graph_api_version']}/{post_id}",
            params={"fields": field},
            headers={"Authorization": f"Bearer {token}"},
        )
        data = resp.json()
        if resp.status_code >= 400:
            print(f"[meta_client] Could not read post {post_id} ({resp.status_code}): {data}")
            return None
        return str(data.get(field) or "").strip()
    except Exception as e:
        print(f"[meta_client] Could not read post {post_id}: {e}")
        return None


async def get_lead_name_async(user_key: str) -> Optional[str]:
    """Display name of the person behind an ig_/fb_ lead who has messaged us, or None.
    Facebook refuses the profile lookup, but the conversation list names them. Instagram: their profile, and since
    it refuses many leads too ("user consent is required"), else their @username from that same list."""
    prefix, _, recipient_id = user_key.partition("_")
    channel = "facebook" if prefix == "fb" else "instagram"
    token, base_url = _token_and_base(channel)
    if not token:
        return None
    root = f"{base_url}/{get_meta_settings()['graph_api_version']}"
    platform = "messenger" if channel == "facebook" else "instagram"
    lookups = [(f"{root}/me/conversations", {"platform": platform, "user_id": recipient_id, "fields": "participants"})]
    if channel == "instagram":  # the profile first: it also has their real name
        lookups.insert(0, (f"{root}/{recipient_id}", {"fields": "name,username"}))

    problem = "no name returned"
    for url, params in lookups:
        try:
            resp = await _get_client().get(url, params=params, headers={"Authorization": f"Bearer {token}"}, timeout=5.0)
            data = resp.json()
            if resp.status_code >= 400:
                problem = f"({resp.status_code}) {data}"
                continue
            if "platform" in params:  # the list also holds our own account: take the lead's entry
                people = [p for c in data.get("data", []) for p in c.get("participants", {}).get("data", [])]
                data = next((p for p in people if p.get("id") == recipient_id), {})
            name, handle = data.get("name"), data.get("username")
            if name or handle:
                return f"{name} (@{handle})" if name and handle else name or f"@{handle}"
        except Exception as e:
            problem = repr(e)
    print(f"[meta_client] Could not read the name of {user_key}: {problem}")
    return None


async def reply_to_comment_async(comment_id: str, message: str, channel: Optional[str] = None) -> dict:
    """Posts a public direct reply to an Instagram or Facebook comment."""
    endpoint = f"{comment_id}/comments" if channel == "facebook" else f"{comment_id}/replies"
    return await _meta_post(endpoint, {"message": message}, channel=channel)


# [PRIVATE-DM OFF]
# async def send_private_reply_async(comment_id: str, message: str, channel: Optional[str] = None) -> dict:
#     """Sends a private DM to a user from their comment (Private Reply API)."""
#     return await _meta_post("me/messages", {"recipient": {"comment_id": comment_id}, "message": {"text": message}}, channel=channel)


async def send_direct_message_async(recipient_id: str, message: str, channel: Optional[str] = None) -> dict:
    """Sends a direct message (DM) to an Instagram/Facebook user."""
    return await _meta_post("me/messages", {"recipient": {"id": recipient_id}, "message": {"text": message}}, channel=channel)


async def send_quick_replies_async(recipient_id: str, message: str, buttons: list, channel: Optional[str] = None) -> dict:
    """
    Sends interactive quick-reply buttons (up to 10 buttons) to Instagram or Facebook Messenger.
    """
    clean_buttons = [str(b).strip()[:20] for b in (buttons or []) if str(b).strip()][:10]
    if not clean_buttons:
        return await send_direct_message_async(recipient_id, message, channel=channel)

    quick_replies = [
        {
            "content_type": "text",
            "title": title,
            "payload": title,
        }
        for title in clean_buttons
    ]
    payload = {
        "recipient": {"id": recipient_id},
        "message": {
            "text": message,
            "quick_replies": quick_replies,
        },
    }
    return await _meta_post("me/messages", payload, channel=channel)


def _attachment_key(media_url: str, channel: Optional[str]) -> str:
    return f"meta_att:{channel or 'instagram'}:{hashlib.sha1(media_url.encode()).hexdigest()}"


async def upload_attachment_async(media_url: str, media_type: str, channel: Optional[str] = None) -> Optional[str]:
    """
    Uploads media to Meta once and returns its reusable attachment_id, cached in Redis per channel + URL.
    Only the first upload pays Meta's 10-25 s fetch; every later send by id takes about a second.
    Returns None when the upload fails (the caller then sends the plain URL).
    ponytail: ids are never expired proactively; a send that fails by id but works by URL drops the cached id.
    """
    from src.services.redis_client import get_async_redis_connection

    key = _attachment_key(media_url, channel)
    try:
        cached = await get_async_redis_connection().get(key)
    except Exception as e:  # Redis down: still works, just uploads every time
        print(f"[meta_client] attachment cache read failed: {e}")
        cached = None
    if cached:
        return str(cached)

    body = {"message": {"attachment": {"type": media_type, "payload": {"url": media_url, "is_reusable": True}}}}
    if channel != "facebook":
        body["platform"] = "instagram"
    res = await _meta_post("me/message_attachments", body, channel=channel, timeout=MEDIA_TIMEOUT)
    attachment_id = res.get("attachment_id") if isinstance(res, dict) else None
    if not attachment_id:
        return None
    try:
        await get_async_redis_connection().set(key, str(attachment_id))
    except Exception as e:
        print(f"[meta_client] attachment cache write failed: {e}")
    return str(attachment_id)


async def send_media_message_async(recipient_id: str, media_type: str, media_url: str, channel: Optional[str] = None) -> dict:
    """Sends a media attachment (video, image, audio) to an Instagram/Facebook user."""
    def message(payload: dict) -> dict:
        return {"recipient": {"id": recipient_id}, "message": {"attachment": {"type": media_type, "payload": payload}}}

    def failed(res) -> bool:
        return isinstance(res, dict) and "error" in res

    # Videos are the same few files for every customer, so they are uploaded once and sent by id.
    # Images (the per-customer payment QR) are one-off URLs: sent directly.
    attachment_id = await upload_attachment_async(media_url, media_type, channel) if media_type == "video" else None
    if attachment_id:
        res = await _meta_post("me/messages", message({"attachment_id": attachment_id}), channel=channel, timeout=MEDIA_TIMEOUT)
        if not failed(res):
            return res

    res = await _meta_post("me/messages", message({"url": media_url, "is_reusable": True}), channel=channel, timeout=MEDIA_TIMEOUT)
    if attachment_id and not failed(res):
        # The URL worked where the cached id did not: the id is stale, so re-upload on the next send.
        try:
            from src.services.redis_client import get_async_redis_connection
            await get_async_redis_connection().delete(_attachment_key(media_url, channel))
        except Exception:
            pass
    return res
