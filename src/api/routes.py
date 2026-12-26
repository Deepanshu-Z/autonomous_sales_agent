"""
routes.py — FastAPI route definitions for WhatsApp Webhook and Admin endpoints.
"""

import os
import time
import json
import base64
import hashlib
import hmac
import asyncio
import httpx
from fastapi import APIRouter, Request, Response

from src.api.deps import extract_phone
from src.services.interakt import (
    send_text_message_async,
    assign_chat_to_agent_async,
    verify_webhook_signature,
)
from src.state.csv_logger import log_message_async
from src.state.chat_history import (
    save_message_async,
    get_recent_history_async,
    get_full_history_for_agent_async,
)
from src.state.chat_state import (
    is_escalated_async,
    mark_escalated_async,
    get_user_state_async,
    mark_lead_activity,
    save_user_state_async,
    extract_and_update_slots,
    matches_any,
    advance_stage,
)
from src.state.payment_status import is_payment_verified
from src.workers.batching import add_message_to_batch_async
from src.workers.tasks import is_target_ad_or_message, check_target_ad, get_next_agent_email
from src.services.agent_handoff import OWNER_EMAIL, execute_agent_handoff_async
from src.services.rate_limiter import is_rate_limited
from src.core.lead_logger import log_lead_action, extract_lead_details
from src.services.razorpay_service import (
    verify_webhook_signature as verify_razorpay_signature,
    fulfill_razorpay_payment_async,
)

router = APIRouter()

AGENT_TRIGGER_WORDS = ["agent", "human", "talk to someone", "real person", "representative"]  # not "support": "ok, I will call support" is no request


_MEDIA_KINDS = ("image", "document", "video", "audio", "sticker")


def _media_kind(message: dict):
    """'image' / 'document' / ... when the inbound message is media, else None.
    Checks Interakt's message_content_type plus media_type/type, whatever shape they arrive in."""
    raw = " ".join(
        str(message.get(k) or "") for k in ("message_content_type", "media_type", "type")
    ).lower()
    kind = next((k for k in _MEDIA_KINDS if k in raw), None)
    if not kind and message.get("media_url"):
        kind = "image"
    return kind


def _extract_message_text(message: dict) -> str:
    """Extract clean text from message dict, handling text, button replies, or interactive objects."""
    if not isinstance(message, dict):
        return str(message or "")

    extracted_text = ""

    # 1. Check direct button_reply or interactive dict
    if "button_reply" in message and isinstance(message["button_reply"], dict):
        extracted_text = message["button_reply"].get("title") or message["button_reply"].get("id") or ""

    if not extracted_text:
        interactive = message.get("interactive")
        if isinstance(interactive, dict):
            btn = interactive.get("button_reply") or interactive.get("list_reply")
            if isinstance(btn, dict):
                extracted_text = btn.get("title") or btn.get("id") or ""

    if not extracted_text:
        raw = message.get("message", "")
        if isinstance(raw, dict):
            btn = raw.get("button_reply") or raw.get("interactive", {}).get("button_reply")
            if isinstance(btn, dict):
                extracted_text = btn.get("title") or btn.get("id") or ""
            else:
                extracted_text = raw.get("title") or raw.get("text") or ""
        elif isinstance(raw, str):
            trimmed = raw.strip()
            if trimmed.startswith("{") and trimmed.endswith("}"):
                try:
                    parsed = json.loads(trimmed)
                    if isinstance(parsed, dict):
                        btn = parsed.get("button_reply") or parsed.get("interactive", {}).get("button_reply")
                        if isinstance(btn, dict):
                            extracted_text = btn.get("title") or btn.get("id") or trimmed
                except Exception:
                    pass
            if not extracted_text:
                extracted_text = raw

    if not extracted_text:
        extracted_text = str(message.get("text") or message.get("body") or "")

    extracted_text = (extracted_text or "").strip()
    if extracted_text.lower() in ("none", "null", "undefined"):
        extracted_text = ""

    # Media (screenshot / photo / PDF / voice note): Interakt sends message=null + a content type.
    # Tag it so the bot can say it can't read media, instead of seeing a blank (or "None") message.
    media_kind = _media_kind(message)
    if media_kind:
        extracted_text = f"[MEDIA:{media_kind}]" + (f"\n{extracted_text}" if extracted_text else "")

    # Capture Quoted / Replied message context (when user swipes right / drags to reply)
    quoted_text = ""
    ctx = message.get("context") if isinstance(message, dict) else None
    if isinstance(ctx, dict):
        q_msg = ctx.get("quoted_message")
        if isinstance(q_msg, dict):
            quoted_text = q_msg.get("body") or q_msg.get("text") or ""
        elif isinstance(q_msg, str):
            quoted_text = q_msg
        if not quoted_text:
            quoted_text = ctx.get("quoted_message_body") or ctx.get("body") or ctx.get("text") or ""
    elif isinstance(message, dict) and "quoted_message" in message:
        q_msg = message.get("quoted_message")
        if isinstance(q_msg, dict):
            quoted_text = q_msg.get("body") or q_msg.get("text") or ""
        elif isinstance(q_msg, str):
            quoted_text = q_msg

    if quoted_text and quoted_text.strip():
        return f"[Replying to: \"{quoted_text.strip()}\"]\n{extracted_text}"

    return extracted_text


@router.get("/health")
async def health_check():
    return {"status": "healthy", "service": "sensationz-whatsapp-ai"}

@router.get("/")
async def uptime():
    return {"status": "healthy", "service": "sensationz-whatsapp-ai"}



from pydantic import BaseModel

class SyncEmailPayload(BaseModel):
    phone: str     
    email: str

@router.post("/api/sync-email")
async def sync_customer_email_endpoint(payload: SyncEmailPayload):
    """
    Direct sync endpoint for CRM Sales Agent and manual coordinators.
    Updates customer's Gmail in state across Memory, Redis, and Supabase,
    and automatically stages the enrollment to sensationz-hono if payment is complete.
    """
    from src.services.hono_staging_client import clean_email, stage_ai_enrollment_async
    from src.core.helpers.contact_phone import channel_of, is_meta_user_key
    from src.state.chat_state import phone_concurrency_lock, get_user_state_async, save_user_state_async

    normalized_email = clean_email(payload.email)
    if not normalized_email:
        return {"success": False, "error": f"Invalid email format: {payload.email}"}

    phone = str(payload.phone or "").strip()
    if not phone:
        return {"success": False, "error": "Phone number is required"}

    async with phone_concurrency_lock(phone):
        state = await get_user_state_async(phone)
        state["student_email"] = normalized_email
        state["awaiting_email_fulfillment"] = False
        await save_user_state_async(phone, state)
        # Instagram/Facebook clients have no phone: their own typed number (set after paying) is the contact; until
        # then nothing is staged. WhatsApp: the key is the number.
        contact = state.get("contact_phone") if is_meta_user_key(phone) else phone
        if is_payment_verified(state) and contact:
            from src.services.payment_ledger import schedule_email_attach
            schedule_email_attach(contact, normalized_email)  # background: Gmail onto their payment rows

        staged_res = None
        # If student already paid or is enrolled, auto-stage to Hono backend
        if is_payment_verified(state) and contact:
            try:
                staged_res = await stage_ai_enrollment_async(
                    email=normalized_email,
                    contact=contact,
                    course=state.get("course") or "yoga",
                    timing=state.get("selected_timing") or state.get("timing"),
                    teacher=state.get("selected_teacher") or state.get("teacher"),
                    days=state.get("days") or state.get("selected_days"),
                    days_code=state.get("days_code"),
                    package_duration=state.get("package") or state.get("selected_duration"),
                    payment_id=state.get("payment_id") or state.get("order_id"),
                    amount=state.get("paid_amount") or 0.0,
                    start_date=state.get("preferred_start_iso"),
                    source=channel_of(phone),
                )
                if staged_res and staged_res.get("success"):
                    state["staged_enrollment"] = True
                    state["staged_id"] = staged_res.get("staged_id") or staged_res.get("profile_id")
                    await save_user_state_async(phone, state)
            except Exception as e:
                print(f"[routes] Error staging enrollment on sync-email: {e}")

    return {
        "success": True,
        "phone": phone,
        "email": normalized_email,
        "staged": bool(state.get("staged_enrollment")),
        "staging_details": staged_res,
    }


@router.get("/chat-history/{phone}")
async def view_chat_history(phone: str):
    return await get_full_history_for_agent_async(phone)


@router.get("/qr-image/{code_id}.png")
async def get_qr_image_png(code_id: str):
    """
    Proxies dynamic Razorpay QR codes as clean PNG images with a valid .png extension
    required by WhatsApp Business API / Interakt media delivery.
    """
    clean_id = code_id.replace(".png", "").strip()
    target_url = f"https://rzp.io/rzp/{clean_id}"
    try:
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
            resp = await client.get(target_url)
            if resp.status_code == 200 and "image" in resp.headers.get("content-type", ""):
                return Response(
                    content=resp.content,
                    media_type="image/png",
                    headers={
                        "Content-Type": "image/png",
                        "Cache-Control": "public, max-age=86400",
                    },
                )
    except Exception as e:
        print(f"[qr_proxy] Error streaming QR image for {clean_id}: {e}")
    return Response(content="QR Code Image Not Found", status_code=404)


@router.post("/webhook")
async def receive_interakt_webhook(request: Request):
    raw_body = await request.body()
    try:
        data = await request.json()
    except Exception:
        data = {}

    event_type = data.get("type", "unknown")

    signature = request.headers.get("Interakt-Signature", "")
    if not verify_webhook_signature(raw_body, signature):
        print(f"[api]  Signature verification FAILED. Signature header: '{signature[:20]}...'")
        log_lead_action(
            lead_no="Unknown",
            lead_details="N/A",
            action_taken="IGNORED",
            reason="Invalid Interakt-Signature header",
        )
        return {"status": "invalid signature"}

    if event_type == "Webhook Test":
        print("[api]  Interakt 'Webhook Test' event verified successfully!")
        return {"status": "ok", "message": "Webhook Test received"}

    if event_type != "message_received":
        print(f"[api] Webhook event '{event_type}' ignored (non-lead event)")
        return {"status": "ignored"}

    customer = data.get("data", {}).get("customer", {})
    message = data.get("data", {}).get("message", {})
    phone = extract_phone(customer)
    text = _extract_message_text(message)
    referral = message.get("referral", {}) or {}

    if isinstance(referral, dict):
        traits = customer.get("traits", {}) if isinstance(customer, dict) else {}
        ad_tag = (
            referral.get("ad_tag")
            or referral.get("tag")
            or traits.get("ad_tag")
            or traits.get("tag")
            or (customer.get("tags")[0] if isinstance(customer.get("tags"), list) and customer.get("tags") else None)
            or referral.get("headline")
        )
        if ad_tag and "ad_tag" not in referral:
            referral["ad_tag"] = ad_tag

    limited, rl_info = await is_rate_limited(phone)
    if limited:
        print(f"[api] ⚠️ Rate limit exceeded for {phone}: {rl_info.get('count')}/{rl_info.get('limit')} msgs in {rl_info.get('window')}s. Dropping message.")
        log_lead_action(
            lead_no=phone,
            lead_details="Rate Limited",
            action_taken="RATE_LIMITED",
            reason=f"Exceeded {rl_info.get('limit')} msgs in {rl_info.get('window')}s",
        )
        return {"status": "ok", "message": "rate_limited"}

    await log_message_async(phone, "user", text)

    try:
        await add_message_to_batch_async(phone, text, referral=referral)
        return {"status": "ok", "message": "enqueued"}
    except Exception as e:
        print(f"[api] Failed to enqueue message, running fallback: {e}")
        return await _process_fallback(phone, text, referral, time.time())


@router.post("/test-webhook")
async def receive_test_webhook(request: Request):
    """Test endpoint — skips signature verification."""
    data = await request.json()
    if data.get("type") != "message_received":
        print(f"[api] Webhook event '{data.get('type')}' ignored (non-lead event)")
        return {"status": "ignored"}

    customer = data.get("data", {}).get("customer", {})
    message = data.get("data", {}).get("message", {})
    phone = extract_phone(customer)
    text = _extract_message_text(message)
    referral = message.get("referral", {}) or {}

    # Enrich referral with ad_tag from customer traits/tags/headline if missing
    if isinstance(referral, dict):
        traits = customer.get("traits", {}) if isinstance(customer, dict) else {}
        ad_tag = (
            referral.get("ad_tag")
            or referral.get("tag")
            or traits.get("ad_tag")
            or traits.get("tag")
            or (customer.get("tags")[0] if isinstance(customer.get("tags"), list) and customer.get("tags") else None)
            or referral.get("headline")
        )
        if ad_tag and "ad_tag" not in referral:
            referral["ad_tag"] = ad_tag

    # ── Independent Rate Limiter ──────────────────────────────────────────
    limited, rl_info = await is_rate_limited(phone)
    if limited:
        print(f"[api] ⚠️ Rate limit exceeded for {phone} (test-webhook). Dropping message.")
        return {"status": "ok", "message": "rate_limited"}

    await log_message_async(phone, "user", text)

    try:
        await add_message_to_batch_async(phone, text, referral=referral)
        return {"status": "ok", "message": "enqueued"}
    except Exception as e:
        print(f"[api] Failed to enqueue test message, running fallback: {e}")
        return await _process_fallback(phone, text, referral, time.time())


# ─────────────────────────────────────────────────────────────────────────────
# Razorpay Webhook & Payment Reconciliation Endpoints (Module 6)
# ─────────────────────────────────────────────────────────────────────────────

@router.post("/api/razorpay/webhook")
@router.post("/razorpay/webhook")
async def receive_razorpay_webhook(request: Request):
    """
    Subtask 6.1: Real-time Razorpay Webhook listener.
    Verifies X-Razorpay-Signature header against the raw body bytes.
    Listens for 'payment.captured' and 'qr_code.credited' events.
    Fulfills payment, updates state to PAID/ENROLLED, and sends WhatsApp confirmation.
    """
    raw_body_bytes = await request.body()
    try:
        raw_body_str = raw_body_bytes.decode("utf-8")
    except Exception:
        raw_body_str = ""

    signature = (
        request.headers.get("X-Razorpay-Signature")
        or request.headers.get("x-razorpay-signature")
        or ""
    )

    if not signature or not verify_razorpay_signature(raw_body_str, signature):
        print(f"[razorpay_webhook] ❌ Razorpay webhook signature verification FAILED. Signature: '{signature[:20]}...'")
        log_lead_action(
            lead_no="Unknown",
            lead_details="Razorpay Webhook",
            action_taken="IGNORED",
            reason="Invalid X-Razorpay-Signature header",
        )
        return Response(
            content=json.dumps({"status": "invalid_signature", "message": "Signature verification failed"}),
            status_code=400,
            media_type="application/json",
        )

    try:
        event_payload = json.loads(raw_body_str)
    except Exception as exc:
        print(f"[razorpay_webhook] ❌ Failed to parse JSON body: {exc}")
        return Response(
            content=json.dumps({"status": "invalid_json"}),
            status_code=400,
            media_type="application/json",
        )

    event_type = event_payload.get("event", "unknown")
    accepted_events = {"payment.captured", "qr_code.credited"}
    if event_type not in accepted_events:
        print(f"[razorpay_webhook] ℹ️ Event '{event_type}' ignored (not in {accepted_events})")
        return {"status": "ignored", "event": event_type}

    print(f"[razorpay_webhook] ✅ Verified payment event received: '{event_type}'")
    try:
        result = await fulfill_razorpay_payment_async(event_payload)
        return {"status": "ok", "event": event_type, "result": result}
    except Exception as exc:
        print(f"[razorpay_webhook] ❌ Payment fulfillment failed for '{event_type}': {exc}")
        return Response(
            content=json.dumps({"status": "error", "message": str(exc)}),
            status_code=500,
            media_type="application/json",
        )


@router.post("/phonepe/webhook")
async def receive_phonepe_webhook(request: Request):
    """
    PhonePe webhook TEST receiver: logs everything PhonePe sends (console + phonepe_webhook.log) and
    always answers 200. Auth: PhonePe sends Authorization = SHA256("user:pass") for the SHA webhook type;
    the docs don't say hex or base64, so both are tried and the log says which matched.
    ponytail: discovery only, never rejects and fulfils nothing. Once the real format is known,
    reject on MISMATCH and hand COMPLETED orders to the payment fulfilment.
    """
    raw = await request.body()
    headers = dict(request.headers)

    user, pwd = os.getenv("PHONEPE_WEBHOOK_USER", ""), os.getenv("PHONEPE_WEBHOOK_PASS", "")
    auth = "unchecked (PHONEPE_WEBHOOK_USER/PASS not set)"
    if user and pwd:
        digest = hashlib.sha256(f"{user}:{pwd}".encode()).digest()
        got = (headers.get("authorization") or "").split(" ")[-1]
        if hmac.compare_digest(got.lower(), digest.hex()):
            auth = "MATCH (hex)"
        elif hmac.compare_digest(got, base64.b64encode(digest).decode()):
            auth = "MATCH (base64)"
        else:
            auth = "MISMATCH"

    try:
        body = json.loads(raw)
    except Exception:
        body = None
    body = body if isinstance(body, dict) else {}
    p = body.get("payload") or {}
    pay = (p.get("paymentDetails") or [{}])[0]
    udf = {k: v for k, v in (p.get("metaInfo") or {}).items() if v}
    print(
        f"[phonepe_webhook] event={body.get('event')} state={p.get('state')} "
        f"merchantOrderId={p.get('merchantOrderId')} orderId={p.get('orderId')} "
        f"amount_inr={(p.get('amount') or 0) / 100} mode={pay.get('paymentMode')} "
        f"txn={pay.get('transactionId')} err={pay.get('errorCode')}/{pay.get('detailedErrorCode')} "
        f"udf={udf} auth={auth}"
    )
    record = {
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "client": request.client.host if request.client else None,
        "auth": auth,
        "headers": headers,
        "body": raw.decode("utf-8", "replace"),
    }
    with open(os.path.join(os.path.dirname(__file__), "..", "..", "phonepe_webhook.log"), "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return {"status": "ok"}


@router.post("/test-razorpay-webhook")
async def receive_test_razorpay_webhook(request: Request):
    """Developer test endpoint for Razorpay payment simulation without signature verification."""
    try:
        event_payload = await request.json()
    except Exception:
        return Response(
            content=json.dumps({"status": "invalid_json"}),
            status_code=400,
            media_type="application/json",
        )

    event_type = event_payload.get("event", "unknown")
    accepted_events = {"payment.captured", "qr_code.credited"}
    if event_type not in accepted_events:
        return {"status": "ignored", "event": event_type}

    # Simulated payments must never reach the payments ledger.
    result = await fulfill_razorpay_payment_async(event_payload, ledger_source=None)
    return {"status": "ok", "event": event_type, "result": result}


# ─────────────────────────────────────────────────────────────────────────────
# Meta WhatsApp Cloud API — Test Webhook Endpoints
# ─────────────────────────────────────────────────────────────────────────────

def _extract_whatsapp_cloud_messages(data: dict) -> list[dict]:
    """Extracts phone, text, and referral from Meta WhatsApp Cloud API or raw JSON."""
    items = []
    if not isinstance(data, dict):
        return items

    # 1. Official Meta Cloud API payload (object: 'whatsapp_business_account')
    if "entry" in data:
        for entry in data.get("entry", []):
            for change in entry.get("changes", []):
                val = change.get("value", {})
                if not isinstance(val, dict):
                    continue
                contacts = {
                    c.get("wa_id"): c.get("profile", {}).get("name", "")
                    for c in val.get("contacts", [])
                    if isinstance(c, dict)
                }
                for msg in val.get("messages", []):
                    if not isinstance(msg, dict):
                        continue
                    sender = msg.get("from")
                    if not sender:
                        continue
                    mtype = msg.get("type", "text")
                    text = ""
                    if mtype == "text":
                        text = msg.get("text", {}).get("body", "")
                    elif mtype == "interactive":
                        interactive = msg.get("interactive", {})
                        text = (
                            interactive.get("button_reply", {}).get("title")
                            or interactive.get("list_reply", {}).get("title")
                            or interactive.get("button_reply", {}).get("id")
                            or ""
                        )
                    elif mtype == "button":
                        text = msg.get("button", {}).get("text", "")
                    elif mtype in _MEDIA_KINDS:
                        caption = (msg.get(mtype) or {}).get("caption") or ""
                        text = f"[MEDIA:{mtype}]" + (f"\n{caption}" if caption else "")

                    if text:
                        referral = msg.get("referral", {}) or {}
                        items.append({
                            "phone": str(sender),
                            "text": text.strip(),
                            "referral": referral,
                            "name": contacts.get(sender, ""),
                        })
        return items

    # 2. Simplified raw JSON for developer testing (curl / Postman)
    phone = data.get("phone") or data.get("from") or data.get("wa_id") or data.get("sender")
    text = data.get("text") or data.get("message") or data.get("body")
    if phone and text and str(text).strip().lower() not in ("none", "null", "undefined"):
        items.append({
            "phone": str(phone),
            "text": str(text).strip(),
            "referral": data.get("referral") or {},
            "name": data.get("name") or "Tester",
        })

    return items


def _is_whatsapp_cloud_status_event(data: dict) -> bool:
    """Checks if payload is a delivery/read receipt from WhatsApp."""
    if isinstance(data, dict) and "entry" in data:
        for entry in data.get("entry", []):
            for change in entry.get("changes", []):
                val = change.get("value", {})
                if isinstance(val, dict) and "statuses" in val and not val.get("messages"):
                    return True
    return False


@router.get("/test-whatsapp-webhook")
async def verify_whatsapp_test_webhook(request: Request):
    """Handles Meta WhatsApp Cloud API webhook verification challenge."""
    params = request.query_params
    mode = params.get("hub.mode")
    token = params.get("hub.verify_token")
    challenge = params.get("hub.challenge")

    expected_tokens = [
        os.getenv("META_VERIFY_TOKEN", "").strip(),
        os.getenv("VERIFY_TOKEN", "").strip(),
    ]
    expected_tokens = [t for t in expected_tokens if t]

    if mode == "subscribe" and token and (token in expected_tokens or not expected_tokens):
        print(f"[whatsapp_cloud] ✅ Webhook verified successfully by Meta!")
        return Response(content=challenge, media_type="text/plain")

    print(f"[whatsapp_cloud] ❌ Verification failed. Token received: '{token}'")
    return Response(content="Forbidden", status_code=403)


@router.post("/test-whatsapp-webhook")
async def receive_whatsapp_test_webhook(request: Request):
    """
    Receives and processes incoming WhatsApp Cloud API webhooks.
    Supports:
    1. Official Meta Cloud API webhook payloads (object: 'whatsapp_business_account')
    2. Status updates (sent/delivered/read) acknowledged with 200 OK
    3. Simplified raw JSON for direct API / Postman / cURL testing
    """
    try:
        data = await request.json()
    except Exception:
        return {"status": "invalid_json"}

    extracted_items = _extract_whatsapp_cloud_messages(data)
    if not extracted_items:
        if _is_whatsapp_cloud_status_event(data):
            return {"status": "ok", "message": "status_acknowledged"}
        print("[whatsapp_cloud] ℹ️ Webhook event ignored (no message text found)")
        return {"status": "ignored", "message": "no_messages_found"}

    results = []
    for item in extracted_items:
        raw_phone = item["phone"]
        text = item["text"]
        referral = item.get("referral") or {}
        name = item.get("name") or ""

        clean_num = str(raw_phone).replace("+", "").strip()
        user_key = clean_num

        limited, rl_info = await is_rate_limited(user_key)
        if limited:
            print(f"[whatsapp_cloud] ⚠️ Rate limit exceeded for {user_key}. Dropping.")
            results.append({"phone": user_key, "status": "rate_limited"})
            continue

        await log_message_async(user_key, "user", text)

        try:
            await add_message_to_batch_async(phone=user_key, text=text, referral=referral)
            results.append({"phone": user_key, "status": "enqueued"})
        except Exception as e:
            print(f"[whatsapp_cloud] Failed to enqueue message, running fallback: {e}")
            fb_res = await _process_fallback(user_key, text, referral, time.time())
            results.append({"phone": user_key, "status": "fallback", "result": fb_res})

    return {"status": "ok", "processed": results}


async def _process_fallback(phone: str, text: str, referral: dict, start_time: float):
    """Fallback processor when Redis or batching is unreachable."""
    is_target, reason = check_target_ad(text, referral, phone)
    lead_details = extract_lead_details(referral, phone=phone)

    if not is_target:
        log_lead_action(
            lead_no=phone,
            lead_details=lead_details,
            action_taken="IGNORED",
            reason=reason,
        )
        return {"status": "ignored, not matching target ad"}

    try:
        state = await get_user_state_async(phone)
        mark_lead_activity(state)
        if not state.get("is_target_ad"):
            state["is_target_ad"] = True
        if referral and isinstance(referral, dict):
            ad_id = referral.get("ad_id") or referral.get("source_id")
            if ad_id:
                state["ad_id"] = str(ad_id)
            ad_tag = referral.get("ad_tag") or referral.get("tag") or referral.get("headline")
            if ad_tag:
                state["ad_tag"] = str(ad_tag)
        await save_user_state_async(phone, state)
    except Exception:
        state = {}

    lead_details = extract_lead_details(referral, state=state, phone=phone)

    try:
        await save_message_async(phone, "user", text)
    except Exception:
        pass

    cmd = (text or "").strip().lower()
    if cmd in ["#summary", "/summary", "#info", "#client", "summary"]:
        from src.core.helpers.client_summary import get_client_summary_async
        summary_text = await get_client_summary_async(phone)
        await send_text_message_async(phone, summary_text)
        log_lead_action(
            lead_no=phone,
            lead_details=lead_details,
            action_taken="REPLIED",
            reason="Summary command executed",
        )
        return {"status": "summary", "reply": summary_text}

    if await is_escalated_async(phone):
        log_lead_action(
            lead_no=phone,
            lead_details=lead_details,
            action_taken="IGNORED",
            reason="Already escalated to human agent (AI staying out)",
        )
        return {"status": "escalated"}

    if not state.get("already_assigned"):
        is_interakt = not (phone.startswith("wa_") or phone.startswith("ig_") or phone.startswith("fb_"))
        if OWNER_EMAIL and is_interakt:
            success = await assign_chat_to_agent_async(phone, OWNER_EMAIL)
            if success:
                state["already_assigned"] = True
                state["assigned_agent_email"] = OWNER_EMAIL
                await save_user_state_async(phone, state)
        else:
            state["already_assigned"] = True
            await save_user_state_async(phone, state)

    text_lower = text.lower()
    if matches_any(text_lower, AGENT_TRIGGER_WORDS):
        reply = "Connecting you with our team now. Someone will be with you shortly!"
        await execute_agent_handoff_async(phone, user_reply_text=reply, escalation_reason="Customer requested human agent (Handed off to support team)")
        log_lead_action(
            lead_no=phone,
            lead_details=lead_details,
            action_taken="REPLIED",
            reason="Customer requested human agent (Handed off to support team)",
        )
        return {"status": "handed off"}

    try:
        history = await get_recent_history_async(phone)
    except Exception:
        history = []

    from src.workers.tasks import handle_ai_reply_async
    await handle_ai_reply_async(phone, text, history, start_time, referral=referral)
    log_lead_action(
        lead_no=phone,
        lead_details=lead_details,
        action_taken="REPLIED",
        reason=f"{reason} — AI response sent",
    )
    return {"status": "ok"}


# ── CRM Urgency page (admin) ───────────────────────────────────────────────────
# Called by the CRM server with the shared AUTOMATION_SECRET. The bot owns its state (Redis + Supabase),
# so the CRM never writes it directly.
def _admin_authorized(request: Request) -> bool:
    import hmac
    secret = os.getenv("AUTOMATION_SECRET", "")
    return bool(secret) and hmac.compare_digest(request.headers.get("x-automation-secret", ""), secret)


@router.get("/api/admin/ai-killed")
async def admin_ai_killed(request: Request):
    from fastapi.responses import JSONResponse
    from src.state.chat_state import get_killed_leads
    if not _admin_authorized(request):
        return JSONResponse({"message": "Unauthorized"}, status_code=401)
    return {"killed": await asyncio.to_thread(get_killed_leads)}


@router.post("/api/admin/ai-control")
async def admin_ai_control(request: Request):
    """Body: {"phone", "action": "kill" | "resume" | "assign", "agent_email"?, "by"?}"""
    from fastapi.responses import JSONResponse
    from src.state.chat_state import kill_ai, resume_ai, canonical_phone, is_lead_key
    from src.services.interakt import (
        assign_chat_to_agent_detailed_async, ASSIGNED, AGENT_NOT_FOUND, CUSTOMER_NOT_FOUND, NOT_INTERAKT_CHANNEL,
    )
    if not _admin_authorized(request):
        return JSONResponse({"message": "Unauthorized"}, status_code=401)
    body = await request.json()
    phone = canonical_phone(body.get("phone"))
    action = body.get("action")
    by = str(body.get("by") or "CRM")
    if not is_lead_key(phone):
        return JSONResponse({"message": "A 10-digit Indian mobile number or an Instagram / Facebook lead is required."}, status_code=400)

    if action == "kill":
        return {"phone": phone, "killed": await asyncio.to_thread(kill_ai, phone, by)}
    if action == "resume":
        await asyncio.to_thread(resume_ai, phone)
        return {"phone": phone, "killed": None}
    if action == "assign":
        agent = str(body.get("agent_email") or "").strip()
        if not agent:
            return JSONResponse({"message": "agent_email is required."}, status_code=400)
        result = await assign_chat_to_agent_detailed_async(phone, agent)
        # Interakt only holds WhatsApp chats. For Instagram / Facebook there is nothing for it to confirm:
        # the agent is recorded below and the AI goes off, as for any other assignment.
        if result not in (ASSIGNED, NOT_INTERAKT_CHANNEL):
            reason = {
                AGENT_NOT_FOUND: f"{agent} is not an agent in Interakt.",
                CUSTOMER_NOT_FOUND: "This number has never messaged on Interakt, so it can't be assigned yet.",
            }.get(result, "Interakt did not accept the assignment. Please try again.")
            return JSONResponse({"message": reason, "result": result}, status_code=409)
        # The agent owns the chat now: the AI must not talk over them.
        return {"phone": phone, "killed": await asyncio.to_thread(kill_ai, phone, by, agent)}
    return JSONResponse({"message": "action must be kill, resume or assign."}, status_code=400)



# ── CRM "Message lead" page (admin): AI drafts a message / payment QR, nothing is sent until approved ──
async def _outreach(request: Request, work):
    from fastapi.responses import JSONResponse
    from src.services.crm_outreach import OutreachError
    if not _admin_authorized(request):
        return JSONResponse({"message": "Unauthorized"}, status_code=401)
    try:
        return await work()
    except OutreachError as e:
        return JSONResponse({"message": str(e)}, status_code=e.status)


@router.get("/api/admin/outreach/lead/{phone}")
async def admin_outreach_lead(phone: str, request: Request):
    from src.services.crm_outreach import lead_context
    return await _outreach(request, lambda: lead_context(phone))


@router.post("/api/admin/outreach/draft")
async def admin_outreach_draft(request: Request):
    """Body: {"phone", "kind": "message" | "qr", "by", "instruction"?, "mode"?: "auto" | "prompt" | "form", "details"?}"""
    from src.services.crm_outreach import draft_message, draft_qr, OutreachError

    async def work():
        body = await request.json()
        by = str(body.get("by") or "CRM")
        if body.get("kind") == "message":
            return await draft_message(body.get("phone"), by, body.get("instruction") or "")
        if body.get("kind") == "qr":
            details = body.get("details") if isinstance(body.get("details"), dict) else None
            return await draft_qr(body.get("phone"), str(body.get("mode") or ""), by, details, body.get("instruction") or "")
        raise OutreachError("kind must be message or qr.")
    return await _outreach(request, work)


@router.post("/api/admin/outreach/decide")
async def admin_outreach_decide(request: Request):
    """Body: {"draft_id", "decision": "approve" | "reject", "by", "final_text"?}"""
    from fastapi.responses import JSONResponse
    from src.services.crm_outreach import decide

    async def work():
        body = await request.json()
        final_text = body.get("final_text")
        draft = await decide(
            str(body.get("draft_id") or ""),
            str(body.get("decision") or ""),
            str(body.get("by") or "CRM"),
            final_text if isinstance(final_text, str) else None,
        )
        if draft.get("error"):  # not sent: still pending (can retry) or failed (may have gone out)
            return JSONResponse({"message": draft["error"], "draft": draft}, status_code=502)
        return draft
    return await _outreach(request, work)
