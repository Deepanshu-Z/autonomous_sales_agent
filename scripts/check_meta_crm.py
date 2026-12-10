"""
Self-check: Instagram / Facebook leads in the CRM's admin actions. Offline: every key is blanked before the
imports and every send is faked, so nothing reaches Supabase, Redis, Meta, Interakt or Razorpay.

    venv\\Scripts\\python scripts\\check_meta_crm.py
"""
import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for name in ("SUPABASE_URL", "SUPABASE_KEY", "UPSTASH_REDIS_REST_URL", "UPSTASH_REDIS_REST_TOKEN", "INTERAKT_API_KEY",
             "META_PAGE_ACCESS_TOKEN", "FACEBOOK_PAGE_ACCESS_TOKEN", "RAZORPAY_KEY_ID", "RAZORPAY_KEY_SECRET",
             "CLOUD_TEST_NUMBERS", "TEST_QR_AMOUNT"):
    os.environ[name] = ""
os.environ["REDIS_URL"] = "redis://127.0.0.1:1"
os.environ["AUTOMATION_SECRET"] = "check-secret"

from src.api import routes
from src.core import conversation_handler as ch
from src.services import crm_outreach as co
from src.services import interakt, meta_client, qr_lead_summary, razorpay_service
from src.state import chat_state, csv_logger, chat_history

assert chat_state.supabase is None, "this check must run without a database"
IG, FB = "ig_17841412345678901", "fb_24012345678901234"


# 1. Meta ids are never reshaped into a phone number; phone numbers behave as before.
for key in (IG, FB):
    assert chat_state.canonical_phone(key) == key and chat_state.get_phone_variants(key) == [key], key
    assert chat_state.is_lead_key(key) and co._phone(key) == key, key
assert chat_state.canonical_phone("+91 98765-43210") == "919876543210"
assert "wa_919876543210" in chat_state.get_phone_variants("919876543210")
for bad in ("", "ig_", "12345", "ig_1,phone.eq.x"):
    assert not chat_state.is_lead_key(bad), bad


# 2. Each channel's answer is read correctly.
class Response:  # what Interakt returns
    def __init__(self, status_code, body):
        self.status_code, self.body, self.text = status_code, body, str(body)

    def json(self):
        return self.body


out = interakt.send_outcome
assert out({"recipient_id": "1", "message_id": "m"})[0] == "sent"
assert out({"messages": [{"id": "x"}]})[0] == "sent"
assert out({"error": {"message": "outside the allowed window"}}) == ("not_sent", "outside the allowed window")
assert out({"error": "ReadTimeout"})[0] == "unknown" and out(None)[0] == "unknown"
assert out(Response(200, {"result": True}))[0] == "sent"
assert out(Response(200, {"result": False, "message": "no"}))[0] == "not_sent"
assert out(Response(401, {}))[0] == "not_sent"

REFUSED = {"error": {"message": "outside the allowed window"}}
OK = {"recipient_id": "1", "message_id": "m"}
calls = []


async def noop(*a, **k):
    return None


def faked(answer, label):
    async def send(*a, **k):
        calls.append((label, a))
        return answer
    return send


async def main():
    # 3. A Meta QR image is followed by its caption.
    meta_client.send_media_message_async = faked(OK, "image")
    interakt.send_text_message_async = faked(OK, "text")
    assert await interakt.send_image_message_async(IG, "https://x.invalid/qr.png", caption="Scan & Pay")
    assert [c[0] for c in calls] == ["image", "text"] and calls[1][1][1] == "Scan & Pay", calls

    # 4. A QR the chat app refused is not recorded as sent; one that got through as text is.
    async def fake_qr(**kw):
        return {"id": "qr_TEST", "image_url": "https://x.invalid/qr.png", "raw": {}}

    razorpay_service.create_dynamic_qr_code_async = fake_qr
    interakt.send_image_message_async = faked(False, "image")
    ch.save_message_async = ch.log_message_async = noop
    qr_lead_summary.schedule_qr_lead_summary = lambda *a, **k: None
    course = next(c for c in co.course_options() if c["id"] == "ladies_dance")
    wanted = {"course": "ladies_dance", "package": course["packages"][0]["duration"], "timing": "6-7 pm", "teacher": "aditi"}
    for answer, delivered in ((REFUSED, False), (OK, True)):
        state = {**chat_state.get_default_state(IG), "trust_card_sent_at": 1}
        details = co.validate_qr(wanted, state)
        co._apply_selection(state, details)
        ch.send_text_message_async = faked(answer, "fallback")
        qr = await ch.dispatch_payment_qr_async(IG, state, details["course"], details["package"], force_resend=True)
        assert bool(qr) is delivered and bool(state.get("is_qr_sent")) is delivered, (answer, qr, state.get("stage"))

    # 5. Approving: Instagram's byte limit and the 7-day window are enforced, and the draft stays usable.
    class FakeRedis:
        def __init__(self):
            self.kv = {}

        def set(self, k, v, nx=False, ex=None):
            if nx and k in self.kv:
                return None
            self.kv[k] = v
            return True

        def get(self, k):
            return self.kv.get(k)

        def delete(self, k):
            self.kv.pop(k, None)

        def pipeline(self):
            class Pipe:
                def __getattr__(self, name):
                    return lambda *a, **k: None
            return Pipe()

    co._redis = FakeRedis()
    chat_history.save_message_async = csv_logger.log_message_async = noop
    co._send_text = faked(("sent", None), "approved")
    ago = lambda days: (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()

    async def refused(draft_id, text, words):
        try:
            await co.decide(draft_id, "approve", "admin@x", text)
        except co.OutreachError as e:
            assert words in str(e), e
            assert co._load(draft_id)["status"] == "pending"
            return
        raise AssertionError(f"approved but should be refused: {words}")

    co.get_last_user_message_at = lambda phone: ago(0)
    draft = co._new_draft(IG, "message", "admin@x", text="hi")
    await refused(draft["id"], "न" * 400, "too long for Instagram")  # 400 characters, 1200 bytes
    co.get_last_user_message_at = lambda phone: ago(8)
    await refused(draft["id"], "hi", "more than 7 days old")
    co.get_last_user_message_at = lambda phone: ago(6)
    assert (await co.decide(draft["id"], "approve", "admin@x"))["status"] == "sent"
    co.get_last_user_message_at = lambda phone: ago(30)  # WhatsApp is not blocked here: Interakt answers for itself
    draft = co._new_draft("919999999999", "message", "admin@x", text="hi")
    assert (await co.decide(draft["id"], "approve", "admin@x"))["status"] == "sent"

    # 6. Urgency "assign": Meta records the agent without Interakt; a WhatsApp failure still reports it.
    class Request:
        headers = {"x-automation-secret": "check-secret"}

        def __init__(self, body):
            self.body = body

        async def json(self):
            return self.body

    killed = []
    chat_state.kill_ai = lambda phone, by, agent=None: killed.append((phone, agent)) or {"agent": agent}
    body = {"action": "assign", "agent_email": "agent@x", "by": "admin@x"}
    got = await routes.admin_ai_control(Request({**body, "phone": IG}))
    assert got == {"phone": IG, "killed": {"agent": "agent@x"}} and killed == [(IG, "agent@x")], (got, killed)
    interakt.assign_chat_to_agent_detailed_async = faked(interakt.ASSIGN_FAILED, "assign")
    got = await routes.admin_ai_control(Request({**body, "phone": "919999999999"}))
    assert got.status_code == 409 and len(killed) == 1, (got, killed)

    # 7. Lead names: Instagram's profile, else (the only way for Facebook) the conversation list.
    asked = []

    def graph(profile, people):  # what Meta answers: the profile as (status, body), and who is in the chat
        class Client:
            async def get(self, url, params, **kw):
                asked.append(params.get("platform", "profile"))
                if "platform" in params:
                    return Response(200, {"data": [{"participants": {"data": people}}]})
                return Response(*profile)

        meta_client._get_client = lambda: Client()
        asked.clear()

    meta_client._token_and_base = lambda channel: ("test-token", "https://x.invalid")
    us = {"id": "1", "username": "our_account"}
    lead = {"id": IG[3:], "username": "lead_handle"}
    no_consent = (500, {"error": {"code": 230, "message": "User consent is required to access user profile"}})
    graph((200, {"name": "Priya", "username": "priya"}), [us, lead])
    assert await meta_client.get_lead_name_async(IG) == "Priya (@priya)" and asked == ["profile"], asked
    graph(no_consent, [us, lead])
    assert await meta_client.get_lead_name_async(IG) == "@lead_handle" and asked == ["profile", "instagram"], asked
    graph(no_consent, [us])  # never our own name
    assert await meta_client.get_lead_name_async(IG) is None
    graph(no_consent, [us, {"id": FB[3:], "name": "Asha Rao"}])
    assert await meta_client.get_lead_name_async(FB) == "Asha Rao" and asked == ["messenger"], asked


asyncio.run(main())
print("check_meta_crm: all checks passed")
