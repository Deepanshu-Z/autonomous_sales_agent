"""
crm_outreach.py — the CRM "Message lead" page (admin only).

Drafts a message or a payment QR for one lead (WhatsApp, Instagram or Facebook). Nothing reaches the customer
until an admin approves the draft:

    draft_message / draft_qr  ->  pending draft in Redis (24 h)  ->  decide(approve | reject)  ->  send

The QR preview never calls Razorpay: the live (payable) QR is created only on approval, by the same
dispatch_payment_qr_async the AI uses, so the Razorpay webhook still matches the payment and auto-enrolls.
Prices always come from pricing_engine (never from the AI).
"""

import asyncio
import json
import logging
import os
import re
import time
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from src.core import kb_loader
from src.core.helpers.contact_phone import channel_of, is_meta_user_key
from src.core.helpers.schedule_engine import get_available_days_for_batch, get_available_timings, get_day_code
from src.core.helpers.slot_engine import evaluate_enrollment_slots
from src.core.pricing_engine import (
    WEEK_PASS,
    calculate_exact_fee,
    find_matching_batches,
    get_package_by_duration,
    get_slots_for_teacher,
    get_teachers_for_slot,
    validate_teacher_slot,
)
from src.services.redis_client import get_redis_connection
from src.state.chat_state import (
    canonical_phone,
    get_user_state_async,
    is_ai_killed,
    is_lead_key,
    phone_concurrency_lock,
    save_user_state_async,
)
from src.state.chat_history import get_last_user_message_at
from src.state.payment_status import is_payment_verified

logger = logging.getLogger(__name__)
_redis = get_redis_connection()

DRAFT_TTL = 24 * 60 * 60        # an unapproved draft expires after a day
LOG_TTL = 30 * 24 * 60 * 60     # per-lead history of decided drafts
LOG_SIZE = 20
QR_ERROR = "Error creating QR (please fill correct details): "
SLOT_KEYS = ("course", "package", "timing", "teacher", "days")
TRIAL_STAGES = ("TRIAL_REQUESTED", "TRIAL_STEPS_SENT")
CHANNEL_NAMES = {"whatsapp": "WhatsApp", "instagram": "Instagram", "facebook": "Facebook"}
META_WINDOW_SEC = 7 * 24 * 60 * 60


class OutreachError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# ── Lead + course data ─────────────────────────────────────────────────────────

def _phone(phone: Any) -> str:
    p = canonical_phone(str(phone or ""))
    if not is_lead_key(p):
        raise OutreachError("A 10-digit Indian mobile number or an Instagram / Facebook lead is required.")
    return p


def _selection(state: Dict[str, Any]) -> Dict[str, Optional[str]]:
    """What the lead has picked so far, under the same keys the AI uses."""
    return {
        "course": state.get("course") or None,
        "package": state.get("package") or state.get("selected_duration") or None,
        "timing": state.get("timing") or state.get("selected_timing") or None,
        "teacher": state.get("selected_teacher") or state.get("teacher") or None,
        "days": state.get("days") or state.get("selected_days") or None,
    }


def _course_entry(raw: Any) -> Optional[Dict[str, Any]]:
    if not raw:
        return None
    entry = kb_loader.get_catalog_entry(str(raw).strip())
    if not entry:
        detected = kb_loader.detect_course_from_text(str(raw))
        entry = kb_loader.get_catalog_entry(detected) if detected else None
    return entry


def _package_names(cid: str) -> List[str]:
    return [p["duration"] for p in kb_loader.get_course_data(cid).get("pricing", {}).get("packages", []) if p.get("duration")]


def course_options() -> List[Dict[str, Any]]:
    """Courses a QR can be made for (full data only), with packages + exact prices and every batch."""
    out = []
    for cid in kb_loader.full_kb_course_ids():
        packages = []
        for name in _package_names(cid) + [WEEK_PASS]:
            bill = calculate_exact_fee(cid, name)
            if bill and bill.get("final_payable_amount"):
                packages.append({"duration": bill["duration"], "amount": bill["final_payable_amount"]})
        batches = [
            {"days": b["days"], "time": b["time_12h"], "teachers": b["instructors"]}
            for b in get_available_timings(cid)
        ]
        entry = kb_loader.get_catalog_entry(cid) or {}
        out.append({"id": cid, "name": entry.get("name", cid.title()), "packages": packages, "batches": batches})
    return out


async def lead_context(phone: str) -> Dict[str, Any]:
    phone = _phone(phone)
    state = await get_user_state_async(phone)
    selection = _selection(state)
    entry = _course_entry(selection["course"])
    slots = evaluate_enrollment_slots(state, course_id=entry["id"]) if entry else None
    return {
        "phone": phone,
        "channel": channel_of(phone),
        "lastInboundAt": await asyncio.to_thread(get_last_user_message_at, phone),
        "language": state.get("language"),
        "stage": state.get("stage"),
        "isPaid": is_payment_verified(state),
        "aiKilled": is_ai_killed(phone),
        "isEscalated": bool(state.get("is_escalated")),
        "selection": {**selection, "courseName": entry.get("name") if entry else None},
        "missing": (slots or {}).get("missing_slots", []) if entry else ["Course Selection"],
        "lastQr": {
            "url": state.get("last_qr_url"),
            "amount": state.get("last_qr_amount"),
            "package": state.get("last_qr_package"),
            "sentAt": state.get("qr_sent_at"),
            "generatedAt": state.get("qr_generated_at"),
        } if state.get("last_qr_url") else None,
        "courses": course_options(),
        "history": _log(phone),
    }


# ── QR: validate in code, price in code ────────────────────────────────────────

def _fail(reason: str) -> OutreachError:
    return OutreachError(QR_ERROR + reason, 422)


def _same_teacher(a: str, b: str) -> bool:
    a, b = a.lower(), b.lower()
    return a == b or a in b or b in a


def validate_qr(wanted: Dict[str, Any], state: Dict[str, Any]) -> Dict[str, Any]:
    """Checks course, package, teacher/timing and days against the course data and prices the package.
    Returns the canonical details + amount, or raises OutreachError with the reason."""
    w = {k: (str(wanted.get(k)).strip() if wanted.get(k) else None) for k in SLOT_KEYS}

    entry = _course_entry(w["course"])
    if not w["course"]:
        raise _fail("pick a course.")
    if not entry:
        names = ", ".join(c["name"] for c in kb_loader.get_course_catalog() if c.get("has_full_kb"))
        raise _fail(f"course '{w['course']}' was not found. Courses with a QR: {names}.")
    cid, course_name = entry["id"], entry.get("name", entry["id"].title())
    if not entry.get("has_full_kb"):
        raise _fail(f"{course_name} is sold only through the Sensationz App, so no QR can be made for it.")

    if not w["package"]:
        raise _fail(f"pick a package for {course_name} ({', '.join(_package_names(cid))}).")
    pkg = get_package_by_duration(cid, w["package"])
    if not pkg:
        raise _fail(f"'{w['package']}' is not a {course_name} package. Packages: {', '.join(_package_names(cid))}.")
    package = pkg.get("duration") or w["package"]

    if not w["timing"]:
        if w["teacher"]:
            slots = sorted({s.get("time_12h", "") for s in get_slots_for_teacher(cid, w["teacher"])})
            if slots:
                raise _fail(f"pick a batch timing. {w['teacher']} teaches {course_name} at: {', '.join(slots)}.")
        timings = list(dict.fromkeys(b["time_12h"] for b in get_available_timings(cid)))
        raise _fail(f"pick a batch timing. {course_name} timings: {', '.join(timings)}.")
    if not w["teacher"]:
        teachers = get_teachers_for_slot(cid, w["timing"])
        if len(teachers) == 1:
            w["teacher"] = teachers[0]
        elif teachers:
            raise _fail(f"pick a teacher for {w['timing']}: {', '.join(teachers)}.")
        # no teacher teaches that timing: validate_teacher_slot below names the valid slots

    check = validate_teacher_slot(cid, w["teacher"] or "", w["timing"])
    if not check["is_valid"]:
        raise _fail(check["message"])
    teacher = check["teacher"]
    batch = next(
        (b for b in find_matching_batches(cid, w["timing"]) if any(_same_teacher(teacher, i) for i in b.get("instructors", []))),
        None,
    )
    timing = batch["time_12h"] if batch else w["timing"]

    available_days = get_available_days_for_batch(cid, timing=timing, teacher=teacher)
    if w["days"]:
        code = get_day_code(w["days"])
        days = next((d for d in available_days if code and get_day_code(d) == code), None)
        if not days:
            raise _fail(f"{teacher} teaches the {timing} batch on {' or '.join(available_days) or 'no days'}, not '{w['days']}'.")
    elif len(available_days) == 1:
        days = available_days[0]
    elif available_days:
        raise _fail(f"pick the days for {teacher} at {timing}: {' or '.join(available_days)}.")
    else:
        days = None

    bill = calculate_exact_fee(cid, package)
    if not bill or not bill.get("final_payable_amount") or bill["final_payable_amount"] <= 0:
        raise _fail(f"no price is set for {course_name} {package}.")

    details = {
        "course": cid,
        "courseName": course_name,
        "package": package,
        "timing": timing,
        "teacher": teacher,
        "days": days,
        "amount": bill["final_payable_amount"],
        "basePrice": bill.get("base_price"),
        "offerPrice": bill.get("offer_price"),
        "gstPercentage": bill.get("gst_percentage"),
    }
    # The same completeness check the QR sender runs, so an approved QR can't be refused later.
    slots = evaluate_enrollment_slots(_apply_selection(dict(state), details), course_id=cid)
    if not slots.get("is_complete"):
        raise _fail(f"still missing: {', '.join(slots.get('missing_slots') or ['details'])}.")
    return details


def _apply_selection(state: Dict[str, Any], d: Dict[str, Any]) -> Dict[str, Any]:
    """Writes the approved QR details into the lead's state, under the keys the AI and the QR sender read."""
    # ponytail: picks the lead made for a *different* course are overwritten, not saved to course_selections
    # like a customer-driven course switch. Upgrade path: reuse the switch bookkeeping in handle_incoming_message.
    state["course"] = d["course"]
    if state.get("active_course"):
        state["active_course"] = d["course"]
    state["package"] = state["selected_duration"] = d["package"]
    state["timing"] = state["selected_timing"] = d["timing"]
    state["teacher"] = state["selected_teacher"] = d["teacher"]
    state["days"] = state["selected_days"] = d["days"]
    state["days_code"] = get_day_code(d["days"]) if d["days"] else None
    state["fee"] = d["amount"]
    state["base_fee"] = d.get("basePrice")
    state["offer_fee"] = d.get("offerPrice")
    state["gst_percentage"] = d.get("gstPercentage")
    # An admin-picked package replaces the (discontinued) free-trial path, which would block the QR.
    state["wants_trial"] = False
    if isinstance(state.get("_last_turn"), dict):
        state["_last_turn"] = {**state["_last_turn"], "wants_trial": False}
    if state.get("stage") in TRIAL_STAGES:
        state["stage"] = "PACKAGE_SELECTED"
    return state


def _merge(current: Dict[str, Any], given: Dict[str, Any]) -> Dict[str, Any]:
    """Fields the admin gave win; anything left out comes from the lead's own picks for the same course."""
    given = {k: str(v).strip() for k, v in (given or {}).items() if k in SLOT_KEYS and v and str(v).strip()}
    new_entry, cur_entry = _course_entry(given.get("course")), _course_entry(current.get("course"))
    same_course = not given.get("course") or (new_entry and cur_entry and new_entry["id"] == cur_entry["id"])
    return {**(current if same_course else {}), **given}


async def _extract_details(note: str) -> Dict[str, Any]:
    """AI reads the admin's note into fields only. It never decides validity or price."""
    from langchain_core.messages import HumanMessage, SystemMessage
    from src.core.intent_classifier import _get_classifier_llm

    courses = "; ".join(f"{c['id']} = {c.get('name', c['id'])}" for c in kb_loader.get_course_catalog())
    system = (
        "You read a sales admin's note about which course batch a customer should pay for, and copy its details "
        "into JSON. Return ONLY a JSON object with exactly these keys:\n"
        '{"course": course id or null, "package": e.g. "1 Month", "3 Months", "6 Months", "1 Year", "1 Week Pass" or null, '
        '"timing": batch time written as "H:MM AM to H:MM PM" or null, "teacher": teacher name as written or null, '
        '"days": days as written (e.g. "Tuesday/Thursday") or null}\n'
        f"Course ids: {courses}.\n"
        "Use null for anything the note does not say. Never guess, never fill in defaults, never correct the admin."
    )
    try:
        res = await _get_classifier_llm().ainvoke([SystemMessage(content=system), HumanMessage(content=note)])
        match = re.search(r"\{.*\}", res.content or "", re.S)
        data = json.loads(match.group(0)) if match else {}
    except Exception as exc:
        logger.warning(f"[crm_outreach] QR note extraction failed: {exc}")
        raise OutreachError("The AI could not read that note. Try again, or use the form.", 502)
    return {k: data.get(k) for k in SLOT_KEYS if isinstance(data.get(k), str) and data.get(k).strip()}


def _qr_warnings(state: Dict[str, Any], d: Dict[str, Any]) -> List[str]:
    warnings = []
    if is_payment_verified(state):
        paid = state.get("paid_course") or state.get("course") or "a course"
        warnings.append(f"This lead is already marked as paid ({paid}). Make sure a new payment is really wanted.")
    test_amount = os.getenv("TEST_QR_AMOUNT")
    if test_amount:
        warnings.append(f"Test mode (TEST_QR_AMOUNT is set): the QR will ask for ₹{test_amount}, not ₹{d['amount']:,}.")
    trust = ((kb_loader.get_global_rules() or {}).get("organization") or {}).get("trust_proof") or {}
    if trust.get("send_with_first_qr") and not state.get("trust_card_sent_at"):
        warnings.append("This is the lead's first QR, so the trust card message is sent just before it.")
    return warnings


async def draft_qr(phone: str, mode: str, by: str, details: Optional[Dict[str, Any]] = None, note: str = "") -> Dict[str, Any]:
    phone = _phone(phone)
    note = (note or "").strip()[:500]
    state = await get_user_state_async(phone)
    current = _selection(state)
    if mode == "auto":
        if not current["course"]:
            raise _fail("this lead hasn't picked a course yet. Write a note or use the form.")
        wanted = current
    elif mode == "prompt":
        if not note:
            raise OutreachError("Write what the QR is for, e.g. 'ladies dance 1 month 6-7pm teacher Aditi'.")
        wanted = _merge(current, await _extract_details(note))
    elif mode == "form":
        wanted = _merge(current, details or {})
    else:
        raise OutreachError("mode must be auto, prompt or form.")

    qr = validate_qr(wanted, state)
    return _new_draft(phone, "qr", by, qr=qr, mode=mode, instruction=note or None, warnings=_qr_warnings(state, qr))


# ── Message: AI writes, nothing is sent ────────────────────────────────────────

def _parse_reply(raw: str) -> Tuple[str, Optional[str]]:
    """Same JSON shape the AI uses for live replies: {"reply", "followup"?}."""
    s = (raw or "").strip()
    s = re.sub(r"^```(?:json)?", "", s).strip()
    s = re.sub(r"```$", "", s).strip()
    try:
        parsed = json.loads(s)
        if isinstance(parsed, dict):
            return str(parsed.get("reply") or "").strip(), (str(parsed.get("followup") or "").strip() or None)
    except Exception:
        pass
    return s, None


async def draft_message(phone: str, by: str, instruction: str = "") -> Dict[str, Any]:
    """Writes the next message to the lead with the AI's usual prompt (course data + chat). Read-only:
    unlike handle_incoming_message it never saves state, moves the stage or sends a QR."""
    from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
    from src.core import language_loader
    from src.core import prompt as prompt_module
    from src.core.meta_loader import format_for_meta
    from src.core.conversation_handler import (
        _enforce_json_coupons,
        _format_for_whatsapp,
        _get_reply_llm,
        _sanitize_confirmation_guardrails,
        _sanitize_timing_period_hallucinations,
    )
    from src.state.chat_history import get_recent_history_async

    phone = _phone(phone)
    instruction = (instruction or "").strip()[:1000]
    state = await get_user_state_async(phone)
    entry = _course_entry(state.get("course"))
    cid = entry["id"] if entry else None
    lang = state.get("language") or language_loader.get_default_language()

    messages = [SystemMessage(content=prompt_module.format_system_prompt(state, course_id=cid, detected_language=lang))]
    history = [t for t in await get_recent_history_async(phone, limit=12) if (t.get("content") or "").strip()]
    for turn in history:
        messages.append((HumanMessage if turn.get("role") == "user" else AIMessage)(content=turn["content"].strip()))
    if instruction:
        task = f"Follow this team instruction fully: {instruction} "
    elif history:
        task = "Answer what the customer last said or asked; if nothing is pending, gently move them to the next enrollment step. "
    else:
        task = "There is no chat yet: write a short, friendly opening message that moves them to the next enrollment step. "
    reply_lang = language_loader.reply_language(lang)
    messages.append(HumanMessage(content=(
        f"[NOTE FROM OUR SALES TEAM, not from the customer] Write the next {CHANNEL_NAMES[channel_of(phone)]} message "
        "we will send this customer on your behalf, using the course data and the conversation above. "
        + task
        + ("It is a direct message with a small size limit: at most 800 characters, or 300 in Hindi script. "
           if is_meta_user_key(phone) else "")
        + (f"Reply language: {reply_lang}. " if reply_lang else "")
        + "Reply in the same JSON format as always. Do not use any [ACTION] tags."
    )))

    try:
        res = await _get_reply_llm().ainvoke(messages)
    except Exception as exc:
        logger.warning(f"[crm_outreach] message draft failed: {exc}")
        raise OutreachError("The AI did not answer. Try again in a moment.", 502)

    reply, followup = _parse_reply(res.content)
    reply, followup = _sanitize_confirmation_guardrails(reply, followup, language=lang, state=state)
    text = "\n\n".join(p for p in (reply, followup) if p)
    text = _enforce_json_coupons(text, state, cid)
    text = _sanitize_timing_period_hallucinations(text, cid)
    text = _format_for_whatsapp(re.sub(r"\[[A-Z_]{3,}\]", "", text or ""))
    if is_meta_user_key(phone):  # show the draft as it will arrive: no *bold* marks (length is checked on approve)
        text = format_for_meta(text, max_length=4000)
    if not text:
        raise OutreachError("The AI returned an empty message. Try again.", 502)
    return _new_draft(phone, "message", by, text=text, instruction=instruction or None)


# ── Drafts, approval, sending ──────────────────────────────────────────────────

def _key(draft_id: str) -> str:
    return f"crm_outreach:draft:{draft_id}"


def _save(draft: Dict[str, Any]) -> None:
    _redis.set(_key(draft["id"]), json.dumps(draft), ex=DRAFT_TTL)


def _load(draft_id: str) -> Optional[Dict[str, Any]]:
    if not re.fullmatch(r"[0-9a-f]{32}", str(draft_id or "")):
        return None
    raw = _redis.get(_key(draft_id))
    return json.loads(raw) if raw else None


def _log(phone: str) -> List[Dict[str, Any]]:
    try:
        return [json.loads(x) for x in _redis.lrange(f"crm_outreach:log:{phone}", 0, LOG_SIZE - 1)]
    except Exception as exc:
        logger.warning(f"[crm_outreach] history read failed: {exc}")
        return []


def _new_draft(phone: str, kind: str, by: str, **fields) -> Dict[str, Any]:
    draft = {
        "id": uuid.uuid4().hex,
        "phone": phone,
        "kind": kind,
        "status": "pending",
        "createdBy": by,
        "createdAt": int(time.time()),
        **fields,
    }
    _save(draft)
    return draft


def _finish(draft: Dict[str, Any]) -> Dict[str, Any]:
    _save(draft)
    if draft["status"] in ("sent", "rejected", "failed"):
        key = f"crm_outreach:log:{draft['phone']}"
        pipe = _redis.pipeline()
        pipe.lpush(key, json.dumps(draft))
        pipe.ltrim(key, 0, LOG_SIZE - 1)
        pipe.expire(key, LOG_TTL)
        pipe.execute()
    return draft


async def _send_text(phone: str, text: str) -> Tuple[str, Optional[str]]:
    """("sent" | "not_sent" | "unknown", error). "unknown" = no answer from the chat app, it may have gone out."""
    from src.services.interakt import send_outcome, send_text_message_async

    outcome, reason = send_outcome(await send_text_message_async(phone, text))
    app = CHANNEL_NAMES[channel_of(phone)]
    if outcome == "not_sent":
        return outcome, f"{app} rejected the message: {reason}"
    if outcome == "unknown":
        return outcome, f"{app} did not answer. Check the chat before sending again: it may have gone out."
    return outcome, None


def _length_error(phone: str, text: str) -> Optional[str]:
    channel = channel_of(phone)
    if channel == "instagram" and len(text.encode("utf-8")) > 1000:  # Meta counts bytes: a Hindi letter is 3
        return "The message is too long for Instagram (1,000 bytes max: about 1,000 English or 330 Hindi characters)."
    if channel == "facebook" and len(text) > 1000:
        return "The message is too long for Facebook (1,000 characters max)."
    if len(text) > 4000:
        return "The message is too long for WhatsApp (4,000 characters max)."
    return None


async def _require_reply_window(phone: str) -> None:
    """Instagram / Facebook take no free text 7 days after the lead's last message. Between 24 hours and 7 days it
    depends on whether a click-to-DM ad started the chat: Meta decides, and its refusal is shown to the admin.
    An unknown time is left to Meta too."""
    if not is_meta_user_key(phone):
        return
    last = await asyncio.to_thread(get_last_user_message_at, phone)
    if last and time.time() - datetime.fromisoformat(last).timestamp() > META_WINDOW_SEC:
        app = CHANNEL_NAMES[channel_of(phone)]
        raise OutreachError(f"{app} won't deliver this: the lead's last message is more than 7 days old.", 422)


async def decide(draft_id: str, decision: str, by: str, final_text: Optional[str] = None) -> Dict[str, Any]:
    """Approve (send) or reject a pending draft. Each draft is handled once, even on a double click."""
    if decision not in ("approve", "reject"):
        raise OutreachError("decision must be approve or reject.")
    draft = _load(draft_id)
    if not draft:
        raise OutreachError("This draft has expired or doesn't exist. Create a new one.", 404)
    if draft["status"] != "pending":
        raise OutreachError(f"This draft was already {draft['status']}.", 409)
    text = None
    if decision == "approve" and draft["kind"] == "message":
        text = (final_text if final_text is not None else draft.get("text") or "").strip()
        if not text:
            raise OutreachError("The message is empty.")
        too_long = _length_error(draft["phone"], text)
        if too_long:
            raise OutreachError(too_long)
    if decision == "approve":
        await _require_reply_window(draft["phone"])  # before the lock, so the draft stays pending

    lock = f"crm_outreach:lock:{draft['id']}"
    if not _redis.set(lock, by, nx=True, ex=DRAFT_TTL):
        raise OutreachError("This draft is already being handled.", 409)
    draft.update(decidedBy=by, decidedAt=int(time.time()), error=None)

    def retry_later(error: str) -> Dict[str, Any]:
        # Nothing went out: keep the draft pending so the admin can fix it or try again.
        _redis.delete(lock)
        draft.update(status="pending", error=error, decidedBy=None, decidedAt=None)
        _save(draft)
        return draft

    if decision == "reject":
        draft["status"] = "rejected"
        return _finish(draft)

    phone = draft["phone"]
    try:
        if draft["kind"] == "message":
            from src.state.chat_history import save_message_async
            from src.state.csv_logger import log_message_async

            outcome, error = await _send_text(phone, text)
            if outcome == "not_sent":
                return retry_later(error)
            draft["finalText"] = text
            draft["edited"] = text != draft.get("text")
            if outcome == "unknown":
                draft.update(status="failed", error=error)
                return _finish(draft)
            await save_message_async(phone, "assistant", text)  # the AI sees it as its own last message
            await log_message_async(phone, "ai", text)
            draft["status"] = "sent"
            return _finish(draft)

        from src.core.conversation_handler import dispatch_payment_qr_async

        async with phone_concurrency_lock(phone):
            state = await get_user_state_async(phone)
            try:
                details = validate_qr(draft["qr"], state)  # course data or prices may have changed since the preview
            except OutreachError as exc:
                return retry_later(str(exc))
            _apply_selection(state, details)
            qr = await dispatch_payment_qr_async(phone, state, details["course"], details["package"], force_resend=True)
            if not qr:
                app = CHANNEL_NAMES[channel_of(phone)]
                return retry_later(f"The QR was not sent: Razorpay did not create it, or {app} refused it. Try again in a moment.")
            await save_user_state_async(phone, state)
        draft.update(status="sent", qr=details, qrId=qr.get("id"), qrUrl=qr.get("image_url"))
        return _finish(draft)
    except Exception as exc:
        logger.exception(f"[crm_outreach] sending draft {draft['id']} failed")
        draft.update(status="failed", error=f"Unexpected error ({exc}). Check the chat before sending again: it may have gone out.")
        return _finish(draft)
