"""
chat_state.py — Session state management & funnel stage tracking per unique user.
Stores slot values (batch timing, selected package, app installation, profile status)
and ensures each unique phone number maintains its own isolated conversation state.
"""

import os
import re
from dotenv import load_dotenv
from supabase import create_client
import asyncio
from contextlib import asynccontextmanager
from rapidfuzz import fuzz
from src.core.helpers.contact_phone import is_meta_user_key
# Load environment variables (.env file)
load_dotenv()

# Initialize optional Supabase database client for persistent cloud state
supabase = None
try:
    url = os.getenv("SUPABASE_URL")
    key = os.getenv("SUPABASE_KEY")
    if url and key:
        supabase = create_client(url, key)
except Exception as e:
    print(f"[chat_state] Supabase init error: {e}")

# In-memory session dictionary: maps unique phone number -> user state dictionary
import time
import threading
_memory_lock = threading.RLock()
_memory_sessions: dict[str, dict] = {}



def matches_any(text: str, words: list[str]) -> bool:
    t = text.lower().strip()
    if any(re.search(rf"\b{re.escape(w)}\b", t) for w in words):
        return True
    if len(t) <= 20:
        return any(fuzz.ratio(t, w) > 85 for w in words)
    return False

STAGE_ORDER = [
    "NEW", "ENROLL_ASKED", "ENROLL_CONFIRMED", "TIMING_SELECTED", "TEACHER_SELECTED",
    "DAYS_SELECTED", "PACKAGE_ASKED", "TRIAL_REQUESTED", "TRIAL_STEPS_SENT", "PACKAGE_SELECTED",
    "PAYMENT_QR_SENT", "PAYMENT_CONFIRMED", "READY_FOR_APP_LINK", "APP_LINK_SENT",
    "PROFILE_COMPLETED", "COUPON_SENT", "ENROLLED"
]


def advance_stage(current: str, proposed: str) -> str:
    cur_idx = STAGE_ORDER.index(current) if current in STAGE_ORDER else 0
    new_idx = STAGE_ORDER.index(proposed) if proposed in STAGE_ORDER else 0
    return proposed if new_idx >= cur_idx else current



SILENT_TIMEOUT_REASON = "auto: silent_timeout"
SPAM_KILL_AFTER = 2    # consecutive explicit "spam" messages when not dm_engaged
SPAM_STREAK_KILL = 5   # consecutive noise / emoji / post-engage "spam" messages
_MISSING_COL_RETRY_SEC = 300  # retry schema after 5 min so workers recover once ALTER TABLE runs
_missing_state_columns: dict[str, float] = {}


def _is_col_skipped(col: str) -> bool:
    failed_at = _missing_state_columns.get(col)
    if failed_at is None:
        return False
    if (time.time() - failed_at) >= _MISSING_COL_RETRY_SEC:
        _missing_state_columns.pop(col, None)
        return False
    return True


def update_spam_state(state: dict, intent: str):
    """
    Single source of truth for spam/noise tracking across WhatsApp, Instagram, and Facebook.
    Mutates `state` in place and returns (kill_why: str | None, changed: bool).
    - Paid / QR-sent leads are never killed.
    - course / team / hr resets both streaks and marks dm_engaged = True.
    - greeting leaves both streaks unchanged (blocks hi/spam alternation, never punishes a hello).
    - explicit 'spam' while not dm_engaged kills at SPAM_KILL_AFTER (separate spam_streak avoids 1 ignore + 1 spam false kills).
    - noise / emoji / post-engage 'spam' kills at SPAM_STREAK_KILL.
    """
    engaged = intent in ("course", "team", "hr")
    before_ignored = int(state.get("ignored_streak") or 0)
    before_spam = int(state.get("spam_streak") or 0)
    before_engaged = bool(state.get("dm_engaged"))

    ignored = before_ignored
    spam = before_spam
    dm_engaged = before_engaged
    why = None

    if engaged:
        ignored = 0
        spam = 0
        dm_engaged = True
    elif intent == "greeting":
        pass
    elif intent == "spam" and not dm_engaged:
        spam += 1
        ignored += 1
        if spam >= SPAM_KILL_AFTER:
            why = f"clear spam ({spam}x)"
        elif ignored >= SPAM_STREAK_KILL:
            why = f"{ignored} messages in a row, none a course enquiry"
    else:
        spam = 0
        ignored += 1
        if ignored >= SPAM_STREAK_KILL:
            why = f"{ignored} messages in a row, none a course enquiry"

    changed = (ignored != before_ignored) or (spam != before_spam) or (dm_engaged != before_engaged)
    state["ignored_streak"] = ignored
    state["spam_streak"] = spam
    state["dm_engaged"] = dm_engaged
    if why and is_protected_from_agent_assignment(state)[0]:
        why = None
    return why, changed


def stays_silent(state: dict, intent: str, is_lead: bool) -> bool:
    """
    The one rule for not answering (WhatsApp, Instagram, Facebook): silence needs proof.
    "spam" is proof. "ignore" only means the AI could not tell what was meant ("S", "??", "Cll", an emoji): from a
    stranger it is skipped, from a lead it gets the normal reply, which knows the chat and asks when unsure.
    Paid / QR-sent leads are always answered. update_spam_state still counts every such message and ends long runs.
    """
    if is_protected_from_agent_assignment(state)[0]:
        return False
    return intent == "spam" or (intent == "ignore" and not is_lead)


def mark_escalated(phone: str, reason: str = "manual"):
    """
    Marks a user's phone number as escalated to a human agent so the AI bot stops automated replies.
    Always sets escalation_reason so a manual/standby takeover overwrites any stale silent-timeout reason.
    """
    if supabase:
        try:
            # Upsert into database table 'escalated_chats'
            supabase.table("escalated_chats").upsert({"phone": phone}).execute()
        except Exception as e:
            print(f"[chat_state] mark_escalated DB error: {e}")
    # Also update state in memory session cache
    state = get_user_state(phone)
    state["is_escalated"] = True
    state["escalation_reason"] = reason or "manual"
    save_user_state(phone, state)

def is_escalated(phone: str) -> bool:
    """
    Checks whether a specific phone number has been escalated to a human agent.
    Checks across all phone variants (+91, wa_91, 91, 10-digit).
    """
    variants = get_phone_variants(phone)
    if supabase:
        try:
            # Query Supabase table for escalation status across all variants
            result = (
                supabase.table("escalated_chats")
                .select("phone")
                .in_("phone", variants)
                .limit(1)
                .execute()
            )
            if result.data and len(result.data) > 0:
                return True
        except Exception as e:
            print(f"[chat_state] is_escalated DB error: {e}")
    
    # Fallback to checking in-memory session state
    state = get_user_state(phone)
    return state.get("is_escalated", False)


def clear_escalation(phone: str):
    """
    Removes human agent escalation for a phone number across all variants so the bot can resume automated replies.
    Never clears kill_reason (only resume_ai() undoes a spam or CRM kill).
    """
    variants = get_phone_variants(phone)
    if supabase:
        try:
            for v in variants:
                supabase.table("escalated_chats").delete().eq("phone", v).execute()
        except Exception as e:
            print(f"[chat_state] clear_escalation DB error: {e}")
    state = get_user_state(phone)
    state["is_escalated"] = False
    state["escalation_reason"] = None
    save_user_state(phone, state)


import json
from src.services.redis_client import get_redis_connection
from src.state.payment_status import is_payment_verified

redis_conn = get_redis_connection()
STATE_CACHE_TTL = 60 * 60 * 24 * 30  # 30 days persistence across restarts


# ── AI kill switch (CRM Urgency page) ─────────────────────────────────────────
# A Redis hash "91XXXXXXXXXX" -> {"by", "at", "agent"}, no TTL. Unlike a normal escalation, nothing automatic
# (new ad click, trial "yes", the #bot / reset commands, the follow-up worker) can switch the AI back on:
# only resume_ai(), called from the CRM, does.
AI_KILL_KEY = "ai_killed"


def canonical_phone(phone: str) -> str:
    if is_meta_user_key(phone):  # an Instagram / Facebook id, not a number: never reshape it
        return str(phone)
    digits = re.sub(r"\D", "", str(phone or ""))
    return f"91{digits[-10:]}" if len(digits) >= 10 else str(phone or "")


def is_lead_key(key: str) -> bool:
    """True for a key a lead is stored under: 91XXXXXXXXXX, or an ig_/fb_ id."""
    return bool(re.fullmatch(r"91\d{10}|(?:ig|fb)_\w{1,64}", str(key or "")))


def _iso_to_epoch(val):
    if isinstance(val, (int, float)):
        return int(val)
    if not val:
        return None
    try:
        from datetime import datetime
        return int(datetime.fromisoformat(str(val).replace("Z", "+00:00")).timestamp())
    except Exception:
        return None


def is_ai_killed(phone: str) -> bool:
    try:
        if redis_conn.hexists(AI_KILL_KEY, canonical_phone(phone)):
            return True
    except Exception as e:
        print(f"[chat_state] is_ai_killed Redis error (checking Supabase kill_reason): {e}")
    return bool(get_user_state(phone).get("kill_reason"))


def get_killed_leads() -> dict:
    """{"91XXXXXXXXXX": {"by", "at", "agent"}} for every lead killed from the CRM or auto-spam.
    Note: `agent` is Redis-only (not a column in user_session_state)."""
    killed = {}
    try:
        killed = {p: json.loads(v) for p, v in (redis_conn.hgetall(AI_KILL_KEY) or {}).items()}
    except Exception as e:
        print(f"[chat_state] get_killed_leads Redis error: {e}")
    if supabase and not _is_col_skipped("kill_reason"):
        try:
            rows = (
                supabase.table("user_session_state")
                .select("phone,kill_reason,updated_at")
                .not_.is_("kill_reason", "null")
                .execute()
                .data or []
            )
            for row in rows:
                p = canonical_phone(row.get("phone"))
                if p and p not in killed:
                    killed[p] = {"by": row.get("kill_reason"), "at": _iso_to_epoch(row.get("updated_at")), "agent": None}
        except Exception as e:
            if "kill_reason" in str(e):
                _missing_state_columns["kill_reason"] = time.time()
            else:
                print(f"[chat_state] get_killed_leads Supabase error: {e}")
    return killed


def kill_ai(phone: str, by: str, agent: str = None) -> dict:
    """Stop the AI and every follow-up for this lead until resume_ai()."""
    phone = canonical_phone(phone)
    info = {"by": by, "at": int(time.time()), "agent": agent}
    try:
        redis_conn.hset(AI_KILL_KEY, phone, json.dumps(info))
    except Exception as e:
        print(f"[chat_state] kill_ai Redis error (persisting kill_reason to state): {e}")
    if supabase:
        try:
            supabase.table("escalated_chats").upsert({"phone": phone}).execute()
        except Exception as e:
            print(f"[chat_state] kill_ai escalated_chats DB error: {e}")
    state = get_user_state(phone)
    reset_follow_up_timer(state)  # the follow-up sweep only picks rows with a due time and is_escalated = False
    state["is_escalated"] = True
    state["kill_reason"] = by
    state["escalation_reason"] = by
    if agent:
        state["assigned_agent_email"] = agent
        state["already_assigned"] = True
    save_user_state(phone, state)
    return info


def resume_ai(phone: str):
    """Undo kill_ai(): the AI answers this lead's next message again (follow-ups re-arm after that reply)."""
    phone = canonical_phone(phone)
    try:
        redis_conn.hdel(AI_KILL_KEY, phone)
    except Exception as e:
        print(f"[chat_state] resume_ai Redis error: {e}")
    variants = get_phone_variants(phone)
    if supabase:
        try:
            for v in variants:
                supabase.table("escalated_chats").delete().eq("phone", v).execute()
        except Exception as e:
            print(f"[chat_state] resume_ai escalated_chats delete error: {e}")
    state = get_user_state(phone)
    state["kill_reason"] = None
    state["escalation_reason"] = None
    state["is_escalated"] = False
    save_user_state(phone, state)


def get_default_state(phone: str) -> dict:
    """
    Returns the initial default session state dictionary for a new phone number.
    Ensures new users start fresh with stage 'NEW' and no default timing or package selected.
    """
    return {
        "phone": phone,               # Customer's unique phone number key
        "stage": "NEW",               # Funnel stage: NEW -> ENROLL_ASKED -> ENROLL_CONFIRMED -> TIMING_SELECTED -> TEACHER_SELECTED -> PACKAGE_SELECTED -> PAYMENT_QR_SENT -> PAYMENT_CONFIRMED -> ENROLLED
        "timing": None,               # Selected batch timing string (e.g. "7:00–8:00 AM", syncs with selected_timing)
        "package": None,              # Selected package string (e.g. "3 Months", syncs with selected_duration)
        "fee": None,                  # Package fee string (e.g. "₹1,750")

        # New Interactive Sales & Razorpay Payment Flow Fields
        "selected_timing": None,      # Selected batch timing string (e.g. "5:00 PM to 6:00 PM")
        "selected_teacher": None,     # Selected instructor name (e.g. "Ms. Madhuri")
        "days": None,                 # Selected batch days string (e.g. "Tuesday/Thursday", "Monday to Friday")
        "selected_days": None,        # Selected batch days (synced with days)
        "days_code": None,            # Standard schedule code (e.g. "TT", "SS", "WF", "MTWTF")
        "selected_duration": None,    # Selected package duration (e.g. "3 Months")
        "preferred_start_date": None, # Future joining date (e.g. "1st December", "next month")
        "preferred_start_iso": None,  # That date resolved to YYYY-MM-DD; sent as enrollment start_date
        "order_id": None,             # Razorpay Order ID / QR ID (e.g. "qr_xxxx")
        "payment_status": "NONE",     # Payment lifecycle: "NONE" | "PENDING" | "PAID"
        "reset_at": int(time.time()), # Epoch timestamp when state was initialized / reset

        "student_email": None,              # Customer's Gmail address for in-app account linking
        "contact_phone": None,              # Instagram/Facebook customers only: mobile number they typed after paying (digits with country code)
        "awaiting_email_fulfillment": False, # Flag waiting for user to send Gmail post-payment or post-trial
        "awaiting_trial_email": False,      # Flag waiting for user to send Gmail to schedule trial
        "staged_enrollment": False,         # Boolean flag indicating paid enrollment was staged to sensationz-hono
        "staged_trial": False,              # Boolean flag indicating trial class was staged to sensationz-hono
        "staged_id": None,                  # UUID of the staged record in PendingAiEnrollmentTable or profile_id

        "app_installed": False,       # Boolean flag indicating if user installed the Sensationz App
        "profile_created": False,     # Boolean flag indicating if user created an in-app profile
        "coupon_sent": False,         # Boolean flag indicating if welcome coupon code was delivered
        "wants_trial": False,         # Boolean flag indicating if user preferred a demo/trial class first
        "is_escalated": False,        # Escalation flag to hand off to human agent
        "escalation_reason": None,    # Why escalated (e.g. SILENT_TIMEOUT_REASON, "auto: spam", "meta: standby", "manual")
        "kill_reason": None,          # Set only by kill_ai(); cleared only by resume_ai()
        "ignored_streak": 0,          # Consecutive non-course / noise / emoji / post-engage spam messages
        "spam_streak": 0,             # Consecutive explicit "spam" messages while not dm_engaged
        "dm_engaged": False,          # True after a real non-ad course / team / HR message
        "course": None,               # Active course context (e.g. "yoga", "kathak", None until selected)
        "welcome_sent": False,        # Flag to ensure initial campaign welcome flow fires only once on 1st message
        "welcome_video_sent": False,  # Flag to ensure initial course welcome video fires only once on 1st message
        "app_download_video_sent": False,  # Prevents redundant/spam sends of the app download/install video guide
        "app_links_sent": False,      # Tracks automatic app-link delivery; explicit requests may still resend them
        "trial_video_sent": False,         # Prevents redundant/spam sends of the trial booking video guide

        "is_target_ad": False,        # Whether user verified via secret string (AI enabled)
        "low_confidence_count": 0,     # Consecutive unanswered / low-confidence query count
        "follow_up_count": 0,
        "next_follow_up_due_at": 0,
        "last_topic": 0,
        "refusal_stage": 0,           # 3-step refusal lifecycle: 0=normal, 1=asked reason, 2=solution offered, 3=escalated
    }


def mark_lead_activity(state: dict):
    """Call ONLY when the lead sends a message: stamps updated_at (persisted by save_user_state)."""
    from datetime import datetime, timezone
    state["updated_at"] = datetime.now(timezone.utc).isoformat()


def reset_follow_up_timer(state: dict):
    state["next_follow_up_due_at"] = None
    state["next_followup_due_at"] = None
    state["follow_up_count"] = 0

def arm_followup_timer(state: dict, topic:str , delay_seconds:int = 300):
    """ Call when ever bot sends a reply - start/reset in 5 min"""
    state["next_followup_due_at"] = time.time() + delay_seconds
    state["last_topic"] = topic[:200]
    state["follow_up_count"] = 0


def get_phone_variants(phone: str) -> list:
    """Returns canonical and common key representations for an Indian phone number."""
    if is_meta_user_key(phone):  # an ig_/fb_ id has one form: its digits are not a phone number
        return [phone]
    digits = re.sub(r"\D", "", phone)
    last10 = digits[-10:] if len(digits) >= 10 else digits
    if not last10:
        return [phone]
    return list(dict.fromkeys([
        phone,
        f"wa_91{last10}",
        f"91{last10}",
        last10,
        f"+91{last10}",
        f"wa_{last10}"
    ]))


def _check_sync_paid_status(phone: str, state: dict) -> dict:
    if state.get("payment_status") == "PAID":
        return state
    variants = [p for p in get_phone_variants(phone) if p != phone]
    if not variants:
        return state
    # 1. First check in-memory cache (0ms)
    for alt_phone in variants:
        with _memory_lock:
            entry = _memory_sessions.get(alt_phone)
        if entry:
            alt_st = entry[0] if isinstance(entry, tuple) else entry
            if alt_st and alt_st.get("payment_status") == "PAID":
                for k in ["payment_status", "stage", "is_enrolled", "paid_amount", "order_id", "payment_id", "payment_method", "course", "selected_timing", "timing", "selected_teacher", "teacher", "days", "selected_days", "days_code", "selected_duration", "package", "fee", "preferred_start_date", "preferred_start_iso"]:
                    if alt_st.get(k) is not None:
                        state[k] = alt_st[k]
                return state
    # 2. Check Redis with a single round-trip mget
    try:
        keys = [f"user_state:{alt}" for alt in variants]
        raw_list = redis_conn.mget(keys)
        for raw in raw_list:
            if not raw:
                continue
            alt_st = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
            if isinstance(alt_st, dict) and alt_st.get("payment_status") == "PAID":
                for k in ["payment_status", "stage", "is_enrolled", "paid_amount", "order_id", "payment_id", "payment_method", "course", "selected_timing", "timing", "selected_teacher", "teacher", "days", "selected_days", "days_code", "selected_duration", "package", "fee", "preferred_start_date", "preferred_start_iso"]:
                    if alt_st.get(k) is not None:
                        state[k] = alt_st[k]
                return state
    except Exception:
        pass
    return state


def get_user_state(phone: str) -> dict:
    """
    Retrieves active session state dictionary for a phone number.
    Checks memory cache (5s TTL) -> Redis -> Supabase -> Default.
    Guarantees cross-format phone resolution (+91, wa_91, 91, 10-digit).
    """
    MEMORY_TTL = 5  # seconds — prevents stale reads in multi-worker mode
    variants = get_phone_variants(phone)

    # 1. Check in-memory cache across all variants (with TTL)
    cached_to_check = None
    with _memory_lock:
        for v in variants:
            if v in _memory_sessions:
                entry = _memory_sessions[v]
                if isinstance(entry, tuple):
                    cached_state, cached_at = entry
                    if (time.time() - cached_at) < MEMORY_TTL:
                        cached_to_check = dict(cached_state)
                        break
                elif isinstance(entry, dict):
                    cached_to_check = dict(entry)
                    break

    if cached_to_check is not None:
        state = _check_sync_paid_status(phone, cached_to_check)
        with _memory_lock:
            for v in variants:
                _memory_sessions[v] = (state, time.time())
        return state

    # 2. Check Redis cache across all variants
    state = get_default_state(phone)
    redis_keys = [f"user_state:{v}" for v in variants]
    try:
        raw_list = redis_conn.mget(redis_keys)
        for raw in raw_list:
            if not raw:
                continue
            cached_dict = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
            if isinstance(cached_dict, dict) and any(cached_dict.get(k) for k in ("course", "stage", "timing", "package", "fee", "payment_status")):
                state.update(cached_dict)
                # Bidirectional slot synchronization
                if state.get("selected_timing") and not state.get("timing"):
                    state["timing"] = state["selected_timing"]
                elif state.get("timing") and not state.get("selected_timing"):
                    state["selected_timing"] = state["timing"]
                if state.get("selected_duration") and not state.get("package"):
                    state["package"] = state["selected_duration"]
                elif state.get("package") and not state.get("selected_duration"):
                    state["selected_duration"] = state["package"]
                state = _check_sync_paid_status(phone, state)
                with _memory_lock:
                    for v in variants:
                        _memory_sessions[v] = (state, time.time())
                return state
    except Exception as e:
        print(f"[chat_state] Redis get_user_state read failed (non-fatal): {e}")

    # 3. Fallback to Supabase database lookup across all variants
    if supabase:
        try:
            res = (
                supabase.table("user_session_state")
                .select("*")
                .in_("phone", variants)
                .order("updated_at", desc=True)
                .limit(1)
                .execute()
            )
            if res.data and len(res.data) > 0:
                row = dict(res.data[0])
                raw_topic = row.get("last_topic") or ""
                if isinstance(raw_topic, str) and ("COURSE:" in raw_topic or "TEACHER:" in raw_topic or "PAY:" in raw_topic or "ORDER:" in raw_topic or "EMAIL:" in raw_topic or "PHONE:" in raw_topic or "AMB_HR:" in raw_topic):
                    parts = raw_topic.split("||")
                    clean_topic_parts = []
                    for part in parts:
                        part_str = part.strip()
                        if part_str.startswith("COURSE:"):
                            c_id = part_str.replace("COURSE:", "").strip()
                            if c_id:
                                row["course"] = c_id
                        elif part_str.startswith("TEACHER:"):
                            t_name = part_str.replace("TEACHER:", "").strip()
                            if t_name:
                                row["selected_teacher"] = t_name
                        elif part_str.startswith("PAY:"):
                            p_stat = part_str.replace("PAY:", "").strip()
                            if p_stat:
                                row["payment_status"] = p_stat
                        elif part_str.startswith("ORDER:"):
                            o_id = part_str.replace("ORDER:", "").strip()
                            if o_id:
                                row["order_id"] = o_id
                        elif part_str.startswith("EMAIL:"):
                            e_val = part_str.replace("EMAIL:", "").strip()
                            if e_val:
                                row["student_email"] = e_val
                        elif part_str.startswith("PHONE:"):
                            ph_val = part_str.replace("PHONE:", "").strip()
                            if ph_val and not row.get("contact_phone"):  # the column wins: this text can be cut short
                                row["contact_phone"] = ph_val
                        elif part_str.startswith("AMB_HR:"):
                            amb_val = part_str.replace("AMB_HR:", "").strip()
                            if amb_val.isdigit():
                                row["ambiguous_hour"] = int(amb_val)
                                row["timing_ambiguous"] = True
                        else:
                            clean_topic_parts.append(part_str)
                    row["last_topic"] = "||".join(clean_topic_parts)
                # Sync timing & duration from database row
                if row.get("timing") and not row.get("selected_timing"):
                    row["selected_timing"] = row["timing"]
                if row.get("package") and not row.get("selected_duration"):
                    row["selected_duration"] = row["package"]
                state.update(row)
        except Exception as e:
            print(f"[chat_state] Supabase get_user_state read failed: {e}")

    state = _check_sync_paid_status(phone, state)

    # Save to Redis & memory cache for all variants for future fast reads
    with _memory_lock:
        for v in variants:
            _memory_sessions[v] = (state, time.time())
    try:
        pipe = redis_conn.pipeline()
        for v in variants:
            pipe.setex(f"user_state:{v}", STATE_CACHE_TTL, json.dumps(state))
        pipe.execute()
    except Exception:
        pass

    return state


def save_user_state(phone: str, state: dict):
    """
    Persists updated session state dictionary across Memory, Redis, and Supabase.
    Maintains synchronization across all phone variants (+91, wa_91, 91, 10-digit).
    """
    variants = get_phone_variants(phone)

    # Bidirectional slot synchronization before saving
    if state.get("selected_timing") and not state.get("timing"):
        state["timing"] = state["selected_timing"]
    elif state.get("timing") and not state.get("selected_timing"):
        state["selected_timing"] = state["timing"]
    if state.get("selected_duration") and not state.get("package"):
        state["package"] = state["selected_duration"]
    elif state.get("package") and not state.get("selected_duration"):
        state["selected_duration"] = state["package"]

    with _memory_lock:
        for v in variants:
            _memory_sessions[v] = (state, time.time())

    # Persist in Redis across restarts across all variants
    try:
        pipe = redis_conn.pipeline()
        for v in variants:
            pipe.setex(f"user_state:{v}", STATE_CACHE_TTL, json.dumps(state))
        pipe.execute()
    except Exception as e:
        print(f"[chat_state] Redis save_user_state failed (non-fatal): {e}")

    # Persist in Supabase DB
    if supabase:
        try:
            SUPABASE_STATE_COLUMNS = {
                "phone", "stage", "timing", "package", "fee", "app_installed",
                "profile_created", "coupon_sent", "is_escalated", "is_target_ad",
                "low_confidence_count", "already_assigned",
                "follow_up_count", "next_followup_due_at", "last_topic",
                "is_qr_sent", "requests_qr", "course", "teacher", "qr_id", "payable_amount",
                "updated_at", "qr_sent_at", "qr_generated_at", "lead_name", "contact_phone",
                "ignored_streak", "spam_streak", "dm_engaged", "kill_reason", "escalation_reason",
            }
            db_state = {k: v for k, v in state.items() if k in SUPABASE_STATE_COLUMNS}

            # If row exists under any variant, preserve its canonical database key to avoid duplicates
            target_phone = phone
            try:
                chk = (
                    supabase.table("user_session_state")
                    .select("phone")
                    .in_("phone", variants)
                    .limit(1)
                    .execute()
                )
                if chk.data and len(chk.data) > 0:
                    target_phone = chk.data[0]["phone"]
            except Exception:
                pass

            db_state["phone"] = target_phone
            db_state["timing"] = state.get("selected_timing") or state.get("timing")
            db_state["package"] = state.get("selected_duration") or state.get("package")

            # Dedicated relational columns
            course_val = state.get("course") or None
            teacher_val = state.get("selected_teacher") or state.get("teacher") or None
            db_state["course"] = course_val
            db_state["teacher"] = teacher_val

            # updated_at = last inbound lead message. It is stamped into state only by the
            # inbound pipelines (mark_lead_activity); bot-side writes (follow-ups, handoff,
            # webhooks) must not move it. Absent key => upsert leaves the DB value untouched.
            if not state.get("updated_at"):
                db_state.pop("updated_at", None)

            is_qr = bool(state.get("qr_code_sent") or state.get("is_qr_sent"))
            qr_id_val = state.get("last_qr_id") or state.get("qr_id") or state.get("order_id") or state.get("payment_id") or None
            if qr_id_val and any(str(qr_id_val).startswith(prefix) for prefix in ("qr_", "order_", "pay_")):
                is_qr = True
            db_state["is_qr_sent"] = is_qr
            db_state["qr_id"] = str(qr_id_val) if qr_id_val else None
            db_state["requests_qr"] = bool(state.get("requests_qr"))

            # qr_sent_at is set exactly once, by dispatch_payment_qr_async when a QR is really
            # delivered. Never synthesize it here: the old `elif is_qr: now` fallback re-stamped
            # it on every save for any lead whose state lacked the key (cached state, payment_id
            # / order_id prefixes, backfilled rows), making it track updated_at.
            if not state.get("qr_sent_at"):
                db_state.pop("qr_sent_at", None)
            if not state.get("qr_generated_at"):  # never wipe a saved QR generation time
                db_state.pop("qr_generated_at", None)
            if not state.get("lead_name"):  # never wipe a saved Instagram / Facebook name
                db_state.pop("lead_name", None)
            if not state.get("contact_phone"):  # never wipe a number the customer gave
                db_state.pop("contact_phone", None)

            amt_val = state.get("last_qr_amount") or state.get("paid_amount") or state.get("amount") or state.get("fee")
            if amt_val is not None:
                try:
                    db_state["payable_amount"] = float(amt_val)
                except Exception:
                    pass

            # Encode metadata safely in last_topic to avoid schema cache errors
            meta_parts = []
            if course_val:
                meta_parts.append(f"COURSE:{course_val}")
            if teacher_val:
                meta_parts.append(f"TEACHER:{teacher_val}")
            pay_val = state.get("payment_status") or ("PAID" if state.get("stage") == "ENROLLED" or state.get("is_enrolled") else "")
            if pay_val and pay_val != "NONE":
                meta_parts.append(f"PAY:{pay_val}")
            if qr_id_val:
                meta_parts.append(f"ORDER:{qr_id_val}")
            if amt_val:
                meta_parts.append(f"AMOUNT:{amt_val}")
            email_val = state.get("student_email") or ""
            if email_val:
                meta_parts.append(f"EMAIL:{email_val}")
            if state.get("contact_phone"):
                meta_parts.append(f"PHONE:{state['contact_phone']}")
            if not state.get("timing") and not state.get("selected_timing") and state.get("timing_ambiguous") and state.get("ambiguous_hour"):
                meta_parts.append(f"AMB_HR:{state['ambiguous_hour']}")

            topic_val = str(state.get("last_topic") or "")
            meta_header = "||".join(meta_parts)
            if meta_header:
                db_state["last_topic"] = f"{meta_header}||{topic_val}"[:200]

            if "next_followup_due_at" in db_state and db_state["next_followup_due_at"] is not None:
                val = db_state["next_followup_due_at"]
                if isinstance(val, (int, float)):
                    from datetime import datetime, timezone
                    db_state["next_followup_due_at"] = datetime.fromtimestamp(val, tz=timezone.utc).isoformat()
            newer = (
                "qr_generated_at", "lead_name", "contact_phone",
                "ignored_streak", "spam_streak", "dm_engaged", "kill_reason", "escalation_reason",
            )
            for col in newer:
                if _is_col_skipped(col):
                    db_state.pop(col, None)
            for _ in range(len(newer) + 1):
                try:
                    supabase.table("user_session_state").upsert(db_state, on_conflict="phone").execute()
                    break
                except Exception as e:
                    # A newer column not added in Supabase yet: skip temporarily and save everything else.
                    column = next((c for c in newer if c in db_state and c in str(e)), None)
                    if not column:
                        raise
                    print(f"[chat_state] Column user_session_state.{column} is missing in Supabase; retrying in {_MISSING_COL_RETRY_SEC}s")
                    _missing_state_columns[column] = time.time()
                    db_state.pop(column)
        except Exception as e:
            print(f"[chat_state] Supabase save_user_state failed: {e}")



# ---------------------------------------------------------------------------
# Async non-blocking state wrappers using asyncio.to_thread
# ---------------------------------------------------------------------------
async def get_user_state_async(phone: str) -> dict:
    """Non-blocking async wrapper to retrieve user state."""
    return await asyncio.to_thread(get_user_state, phone)

async def save_user_state_async(phone: str, state: dict):
    """Non-blocking async wrapper to persist user state."""
    return await asyncio.to_thread(save_user_state, phone, state)

async def mark_escalated_async(phone: str, reason: str = "manual"):
    """Non-blocking async wrapper to mark user as escalated."""
    return await asyncio.to_thread(mark_escalated, phone, reason)

async def is_escalated_async(phone: str) -> bool:
    """Non-blocking async wrapper to check escalation status."""
    return await asyncio.to_thread(is_escalated, phone)

async def clear_escalation_async(phone: str):
    """Non-blocking async wrapper to clear escalation."""
    return await asyncio.to_thread(clear_escalation, phone)


MAX_TRACKED_QR_IDS = 5  # QRs live 24h; a client rarely gets more than 2-3 per day


def track_sent_qr(state: dict, qr_id: str) -> None:
    """Remember every QR sent to the client (newest last), so a payment on an OLDER,
    still-valid QR is also found. Only `last_qr_id` used to be kept."""
    if not qr_id:
        return
    qr_ids = [q for q in (state.get("qr_ids_sent") or []) if q != qr_id]
    state["qr_ids_sent"] = (qr_ids + [qr_id])[-MAX_TRACKED_QR_IDS:]
    state["last_qr_id"] = qr_id
    state["order_id"] = qr_id


def get_sent_qr_ids(state: dict) -> list:
    """QR ids sent to this client, newest first. Falls back to last_qr_id/order_id because
    `qr_ids_sent` lives only in the Redis copy of state (Supabase stores just `qr_id`)."""
    candidates = list(reversed(state.get("qr_ids_sent") or [])) + [
        state.get("last_qr_id"), state.get("order_id"), state.get("qr_id"),
    ]
    seen, qr_ids = set(), []
    for qr_id in candidates:
        if isinstance(qr_id, str) and qr_id.startswith("qr_") and qr_id not in seen:
            seen.add(qr_id)
            qr_ids.append(qr_id)
    return qr_ids


def is_at_qr_stage(state_or_phone) -> bool:
    """
    Checks whether a lead has reached the payment / QR scanner stage.
    Leads at this stage:
    - Must NOT be assigned to staff agents on silence.
    - Only receive the 5-minute follow-up reminder.
    - AI remains 100% active and un-escalated to answer future questions.
    """
    if isinstance(state_or_phone, str):
        state = get_user_state(state_or_phone)
    elif isinstance(state_or_phone, dict):
        state = state_or_phone
    else:
        return False

    if not isinstance(state, dict):
        return False

    # Already paid / enrolled is handled separately
    if is_payment_verified(state):
        return False

    # 1. Direct boolean flag indicating QR was sent
    if state.get("qr_code_sent") is True:
        return True

    # 2. Razorpay QR ID tracking (starts with "qr_")
    order_id = str(state.get("order_id") or "")
    if order_id.startswith("qr_"):
        return True

    last_qr_id = str(state.get("last_qr_id") or "")
    if last_qr_id.startswith("qr_"):
        return True

    # 3. QR image link
    if state.get("last_qr_url"):
        return True

    # 4. Funnel stage where QR code was explicitly sent
    stage = str(state.get("stage") or "").upper()
    if stage == "PAYMENT_QR_SENT":
        return True

    # 5. DB last_topic packed with Razorpay QR ID
    last_topic = str(state.get("last_topic") or "")
    if "ORDER:qr_" in last_topic:
        return True

    return False


async def is_at_qr_stage_async(state_or_phone) -> bool:
    """Non-blocking async wrapper to check if lead has reached QR stage."""
    if isinstance(state_or_phone, str):
        state = await get_user_state_async(state_or_phone)
    elif isinstance(state_or_phone, dict):
        state = state_or_phone
    else:
        return False
    return is_at_qr_stage(state)


def is_protected_from_agent_assignment(state: dict) -> tuple[bool, str]:
    """
    Checks if a lead is strictly protected from agent assignment / human escalation.
    Agent assignment is strictly prohibited for:
    - Paid / Enrolled leads (returns (True, "PAID"))
    - QR Sent / Payment Pending leads (returns (True, "QR_SENT"))
    Returns (False, "") for standard pre-QR leads.
    """
    if not isinstance(state, dict):
        return False, ""

    # 1. Paid / Enrolled leads
    if is_payment_verified(state):
        return True, "PAID"

    # 2. QR Sent leads
    if (
        is_at_qr_stage(state)
        or state.get("qr_code_sent") is True
        or state.get("is_qr_sent") is True
        or bool(state.get("qr_id"))
        or str(state.get("order_id") or "").startswith("qr_")
        or str(state.get("last_qr_id") or "").startswith("qr_")
        or state.get("stage") in ("PAYMENT_QR_SENT", "QR_SENT", "PAYMENT_PENDING")
        or "ORDER:qr_" in str(state.get("last_topic") or "")
    ):
        return True, "QR_SENT"

    return False, ""


async def is_protected_from_agent_assignment_async(state_or_phone) -> tuple[bool, str]:
    """Non-blocking async wrapper to check if lead is protected from agent assignment."""
    if isinstance(state_or_phone, str):
        state = await get_user_state_async(state_or_phone)
    elif isinstance(state_or_phone, dict):
        state = state_or_phone
    else:
        return False, ""
    return is_protected_from_agent_assignment(state)



class AsyncPhoneRLock:
    """
    Re-entrant asynchronous lock with optional Redis distributed locking.
    Prevents deadlocks when a coroutine calls nested functions for the same phone.
    """
    def __init__(self, key: str):
        self.key = key
        self._lock = asyncio.Lock()
        self._owner = None
        self._count = 0
        self._redis_locked = False
        self._redis_lock_obj = None

    async def acquire(self, timeout_seconds: float = 30.0, use_redis: bool = False):
        current_task = asyncio.current_task()
        if self._owner == current_task:
            self._count += 1
            return True

        await self._lock.acquire()
        self._owner = current_task
        self._count = 1

        if use_redis and redis_conn and hasattr(redis_conn, "lock"):
            try:
                self._redis_lock_obj = redis_conn.lock(
                    f"phone-lock:{self.key}",
                    timeout=int(timeout_seconds),
                    blocking_timeout=2,
                )
                self._redis_locked = await asyncio.to_thread(self._redis_lock_obj.acquire, False)
            except Exception:
                self._redis_locked = False
        return True

    def release(self):
        current_task = asyncio.current_task()
        if self._owner != current_task:
            return

        self._count -= 1
        if self._count == 0:
            if self._redis_locked and self._redis_lock_obj:
                try:
                    self._redis_lock_obj.release()
                except Exception:
                    pass
                self._redis_locked = False
                self._redis_lock_obj = None
            self._owner = None
            self._lock.release()


_phone_async_locks: dict[str, AsyncPhoneRLock] = {}
_phone_async_locks_mutex = threading.Lock()


def get_phone_async_lock(phone: str) -> AsyncPhoneRLock:
    """Returns an in-process re-entrant AsyncPhoneRLock specific to the canonical phone number."""
    digits = re.sub(r"\D", "", str(phone or ""))
    canonical = digits[-10:] if len(digits) >= 10 else str(phone or "")
    with _phone_async_locks_mutex:
        if canonical not in _phone_async_locks:
            _phone_async_locks[canonical] = AsyncPhoneRLock(canonical)
        return _phone_async_locks[canonical]


@asynccontextmanager
async def phone_concurrency_lock(phone: str, timeout_seconds: float = 30.0):
    """
    Guarantees serialized, re-entrant execution per customer phone number.
    Acquires an in-process AsyncPhoneRLock, and optionally a Redis distributed lock
    if Redis is operational, preventing race conditions between incoming messages
    and asynchronous webhook fulfillments.
    """
    rlock = get_phone_async_lock(phone)
    await rlock.acquire(timeout_seconds=timeout_seconds)
    try:
        yield
    finally:
        rlock.release()


def reset_user_state(phone: str) -> dict:
    """Completely resets a user's session state in-memory, in Redis, and in Supabase across all phone variants."""
    variants = get_phone_variants(phone)
    with _memory_lock:
        for v in variants:
            _memory_sessions.pop(v, None)

    for v in variants:
        try:
            redis_conn.delete(f"user_state:{v}")
            redis_conn.delete(f"phone-lock:{v}")
            redis_conn.delete(f"is_processing:{v}")
            redis_conn.delete(f"pending_queue:{v}")
            redis_conn.delete(f"history:{v}")
        except Exception as e:
            print(f"[chat_state] Redis reset error for {v}: {e}")

    if supabase:
        try:
            for v in variants:
                supabase.table("user_session_state").delete().eq("phone", v).execute()
                supabase.table("escalated_chats").delete().eq("phone", v).execute()
                supabase.table("chat_history").delete().eq("phone", v).execute()
        except Exception as e:
            print(f"[chat_state] Supabase reset error for {phone}: {e}")

    initial = get_default_state(phone)
    for v in variants:
        st = get_default_state(v)
        redis_key = f"user_state:{v}"
        try:
            redis_conn.setex(redis_key, STATE_CACHE_TTL, json.dumps(st))
        except Exception:
            pass
        with _memory_lock:
            _memory_sessions[v] = (st, time.time())

    return initial


async def reset_user_state_async(phone: str) -> dict:
    """Non-blocking async wrapper to reset user state."""
    return await asyncio.to_thread(reset_user_state, phone)


def is_user_asking_question(text: str) -> bool:

    """
    Determines whether a user input message is an informational question
    (e.g. asking about video links, pricing, syllabus, faculty, or demo sessions)
    rather than a simple procedural step selection or initial greeting.
    """
    txt = text.lower().strip()
    
    # Question marks explicitly signal an informational question
    if "?" in txt:
        return True
    
    # Explicit enrollment intent statements (e.g. "I want to join...", "enroll karna hai") without question marks are NOT questions
    enroll_statements = ["i want to join", "want to join", "join karna hai", "enroll karna hai", "admission lena hai", "i want to enroll", "mujhe join karna"]
    if any(st in txt for st in enroll_statements) and not any(qw in txt for qw in ["?", "kya", "kaise", "how", "what", "can i"]):
        return False

    # Simple greetings are NOT questions
    if txt in ["hi", "hii", "hello", "hey", "namaste", "good morning", "good evening"]:
        return False

    # Strong single-word keywords that are always questions/informational requests
    strong_question_keywords = [
        "price", "prices", "pricing", "cost", "costs", "costly", "expensive", 
        "fee", "fees", "charge", "charges", "rate", "rates", "rupee", "rupees", "rs",
        "paise", "paisa", "rupaye", "rupay", "dene", "pdnge", "padenge", "lagenge", "lagega", "lagte",
        "pay", "payment", "payments", "refund", "refunds",
        "discount", "discounts", "offer", "offers", "coupon", "coupons",
        "syllabus", "curriculum", "timing", "timings", "schedule", "schedules",
        "demo", "trial", "sample", "video", "videos", "recording", "recordings",
        "detail", "details", "info", "information", "link", "links", "website",
        "teacher", "teachers", "trainer", "trainers", "instructor", "instructors", "faculty"
    ]
    if any(kw in txt for kw in strong_question_keywords):
        return True

    # Priority keywords for class video/demo requests (triggers question mode even for short phrases)
    video_keywords = [
        "video", "videos", "demo", "recording", "recordings",
        "sample", "watch", "link", "trial", "youtube"
    ]
    if any(vk in txt for vk in video_keywords):
        return True
    
    # General informational question keywords
    question_keywords = [
        "who", "what", "where", "how", "why", "which", "when",
        "kitne", "kitna", "kya", "kaun", "kon", "kaunsa", "konsa", "kaunsi", "konsi", "kaise", "kyu", "kyon", "kab",
        "kiska", "kiski", "kiske", "kaha", "kahan",
        "teacher", "teachers", "faculty", "student", "students",
        "discount", "costly", "expensive", "syllabus", "demo", "trial",
        "fees", "btao", "batao", "bataen", "bataiye", "detail", "details", "info", "information"
    ]
    
    words = txt.split()
    # If text contains general question keywords with 2 or more words
    if len(words) >= 2 and any(kw in txt for kw in question_keywords):
        return True
        
    return False

from src.core.coupons import detect_package_from_text, normalize_package_name
from src.core import kb_loader


GREETING_WORDS = ["hi", "hii", "hello", "hey", "namaste", "good morning", "good evening", "good afternoon"]
CONFIRMATION_WORDS = [
    "yes", "yeah", "yep", "sure", "ok", "okay", "enroll", "join",
    "interested", "i want to join", "haan", "han",
    "karna hai", "kar do", "haan ji", "proceed", "done", "thik", "thik hai",
    "accha", "acha", "theek", "theek hai", "sahi", "sahi hai", "got it", "understood", "fine"
]

def normalize_text_for_timing(text: str) -> str:
    t = text.lower().strip()
    # Normalize unicode dashes (en-dash, em-dash, minus, horizontal bar) to standard ASCII hyphen
    t = re.sub(r"[\u2010\u2012\u2013\u2014\u2015\u2212]", "-", t)
    # Replace slashes between digits with hyphen (e.g. 5/6 -> 5-6)
    t = re.sub(r"(\d+)\s*/\s*(\d+)", r"\1-\2", t)
    # Remove :00 minutes e.g. 5:00 -> 5, 6:00 -> 6
    t = re.sub(r"(\d{1,2}):00", r"\1", t)
    return t


def detect_timing_from_text(text: str, course_id: str = "yoga") -> tuple:
    """
    Dynamically identifies a batch timing slot from user text based on the active course's valid timings.
    Supports English, Hindi, Hinglish, compact forms (6am, 5-6pm, subah 6, shaam 7).
    Returns: (timing_str or None, is_ambiguous: bool, ambiguous_range: str)
    """
    if not text:
        return None, False, ""
    t = f" {normalize_text_for_timing(text)} "

    valid_timings = kb_loader.get_valid_timings(course_id)

    is_am = bool(re.search(r"\b(?:am|morning|subah|sawere|savere|mrng|morng)\b", t))
    is_pm = bool(re.search(r"\b(?:pm|evening|shaam|sham|night|raat|dopahar|dophar|dupehar|dupahar|afternoon|aftern|lunch)\b", t))

    def re_has(p):
        return bool(re.search(p, t))

    # Priority 1: Range extraction (e.g. 6-7, 6 to 7, 6 7 am, chhe se saat)
    range_regex = r"(?<![0-9])(\d{1,2})\s*(?:am|pm)?\s*(?:to|-|se|\s)\s*(\d{1,2})\s*(am|pm)?\b"
    compact_regex = r"\b(\d{1,2})(\d{1,2})\s*(am|pm)\b"

    m_compact = re.search(compact_regex, t)
    m_range = re.search(range_regex, t)

    start_hr, end_hr, explicit_merid = None, None, None

    if m_range:
        s_candidate = int(m_range.group(1))
        e_candidate = int(m_range.group(2))
        start_hr, end_hr = s_candidate, e_candidate
        explicit_merid = (m_range.group(3) or "").lower()
        if not explicit_merid and m_range.group(0):
            if "am" in m_range.group(0) and not is_pm:
                explicit_merid = "am"
            elif "pm" in m_range.group(0) and not is_am:
                explicit_merid = "pm"

    if start_hr is None and m_compact:
        start_hr = int(m_compact.group(1))
        end_hr = int(m_compact.group(2))
        explicit_merid = (m_compact.group(3) or "").lower()

    hindi_range_map = [
        (("paanch", "chhe"), 5, 6), (("panch", "che"), 5, 6),
        (("chhe", "saat"), 6, 7), (("che", "saat"), 6, 7),
        (("saat", "aath"), 7, 8), (("aath", "nau"), 8, 9),
        (("das", "gyarah"), 10, 11), (("baarah", "ek"), 12, 1),
        (("chaar", "paanch"), 4, 5)
    ]
    for (w1, w2), s_h, e_h in hindi_range_map:
        if re.search(rf"\b{w1}\s*(?:se|to|-)\s*{w2}\b", t):
            start_hr, end_hr = s_h, e_h
            break

    if start_hr is not None and end_hr is not None:
        merid = explicit_merid or ("am" if is_am and not is_pm else "pm" if is_pm and not is_am else None)
        cands = [vt for vt in valid_timings if re.search(rf"\b{start_hr}(?::00)?\s*(?:to|-|–)\s*{end_hr}", vt)]
        if merid:
            matched = [vt for vt in cands if merid.upper() in vt.upper()]
            if matched:
                return matched[0], False, ""
        elif len(cands) == 1:
            return cands[0], False, ""
        elif len(cands) > 1:
            return None, True, f"{start_hr}:00–{end_hr}:00"

    # Priority 2: Single hours with meridiem
    hour_checks = [
        (5, ["5", "paanch", "panch"]),
        (6, ["6", "chhe", "che"]),
        (7, ["7", "saat"]),
        (8, ["8", "aath"]),
        (10, ["10", "das"]),
        (12, ["12", "baarah"]),
        (4, ["4", "chaar"]),
    ]

    for hr, aliases in hour_checks:
        for alias in aliases:
            is_hr_mentioned = (
                re_has(rf"(?<![0-9\-])\s*{alias}\s*(?:am|morning|subah|sawere)\b")
                or re_has(rf"(?<![0-9\-])\s*{alias}\s*(?:pm|evening|shaam|night|raat|dopahar|afternoon)\b")
                or (is_am and re_has(rf"(?<![0-9\-])\s*{alias}(?:\s*baje|\s*bje|\s*am|\b)"))
                or (is_pm and re_has(rf"(?<![0-9\-])\s*{alias}(?:\s*baje|\s*bje|\s*pm|\b)"))
            )
            if is_hr_mentioned:
                merid = "am" if is_am and not is_pm else ("pm" if is_pm and not is_am else None)
                if not merid:
                    if re_has(rf"(?<![0-9\-])\s*{alias}\s*(?:am|morning|subah|sawere)\b"):
                        merid = "am"
                    elif re_has(rf"(?<![0-9\-])\s*{alias}\s*(?:pm|evening|shaam|night|raat|dopahar|afternoon)\b"):
                        merid = "pm"

                cands = [vt for vt in valid_timings if re.search(rf"\b{hr}(?::00)?\s*(?:to|-|–)", vt)]
                if merid:
                    matched = [vt for vt in cands if merid.upper() in vt.upper()]
                    if matched:
                        return matched[0], False, ""
                    return None, False, ""
                elif len(cands) == 1:
                    return cands[0], False, ""
                elif len(cands) > 1:
                    return None, True, f"{hr}:00"

    # Priority 3: Single bare hour without am/pm (e.g. "6 baje", "7bje", "10 baje")
    for hr, aliases in hour_checks:
        for alias in aliases:
            if re_has(rf"(?<![0-9\-])\s*{alias}(?:\s*baje|\s*bje|\b)"):
                cands = list(dict.fromkeys([vt for vt in valid_timings if re.search(rf"\b{hr}(?::00)?\s*(?:to|-|–)", vt)]))
                has_am_c = any("am" in c.lower() for c in cands)
                has_pm_c = any("pm" in c.lower() for c in cands)
                if len(cands) == 1 or (not (has_am_c and has_pm_c) and cands):
                    return cands[0], False, ""
                elif len(cands) > 1 and has_am_c and has_pm_c:
                    return None, True, f"{hr}:00"

    return None, False, ""


def resolve_llm_reply_tags(reply: str, state: dict, course_id: str = "yoga", user_text: str = "") -> tuple[bool, str]:
    """
    Detects semantic action tags and coupon codes emitted by the LLM.
    1. If [UNLOCK_COUPON] is present:
       - Checks user_text to ensure customer was not merely asking where/how to create a profile.
       - Marks state: profile_created=True, app_installed=True, coupon_sent=True, stage="COUPON_SENT"
       - Replaces [UNLOCK_COUPON] with the secret coupon code & checkout instructions
         via coupons.format_coupon_unlock_delivery().
    2. If an explicit coupon code for course_id is present:
       - Confirms state unlocked.
    Returns (state_unlocked: bool, resolved_reply: str).
    """
    if not reply or not isinstance(state, dict):
        return False, reply or ""

    from src.core import kb_loader
    from src.core.coupons import format_coupon_unlock_delivery

    resolved_reply = reply
    did_unlock = False

    # Guard: If user was asking WHERE or HOW to create a profile (e.g. 'kha bnani h', 'kaise banaye'),
    # any [UNLOCK_COUPON] is a false-positive hallucination and must NOT be unlocked.
    if user_text:
        u_clean = user_text.lower().strip()
        has_help_word = any(w in u_clean for w in ["kha", "kahan", "kaha", "where", "kaise", "how", "kidhar", "link", "steps", "bnani", "banani"])
        has_completion_word = any(w in u_clean for w in ["banadi", "bna di", "bana di", "ho gaya", "done", "created", "completed", "sign up kar", "account bana", "registered"])
        if has_help_word and not has_completion_word:
            resolved_reply = resolved_reply.replace("[UNLOCK_COUPON]", "").strip()
            return False, resolved_reply

    # 1. Check for [UNLOCK_COUPON] action tag
    if "[UNLOCK_COUPON]" in resolved_reply:
        state["profile_created"] = True
        state["app_installed"] = True
        state["coupon_sent"] = True
        state["stage"] = "COUPON_SENT"
        did_unlock = True

        hindi_markers = ["kya", "hai", "mujhe", "batao", "chahiye", "ka", "ki", "ke", "nahi", "haan", "se", "bhi", "aapka", "karein", "hain"]
        has_hindi = any(w in resolved_reply.lower() for w in hindi_markers) or any("\u0900" <= ch <= "\u097F" for ch in resolved_reply)
        lang = "hinglish" if has_hindi else "english"

        coupon_delivery = format_coupon_unlock_delivery(
            state.get("package"),
            course_id=course_id,
            language=lang
        )
        resolved_reply = resolved_reply.replace("[UNLOCK_COUPON]", coupon_delivery).strip()

    # 2. Semantic Fallback: Did LLM confirm user created their profile?
    # e.g. "Aapka profile ban gaya hai", "profile complete ho gaya", "welcome coupon mil gaya"
    # Guard: only if profile was NOT already confirmed, and reply is celebrating completion, NOT guiding to create
    if not did_unlock and not state.get("profile_created"):
        llm_confirmed_profile = bool(re.search(
            r"(?:profile|account)\s*(?:ban\s*g|complete\s*ho\s*g|creat\w+\s*ho\s*g|ban\s*chuki|ban\s*gya|ban\s*gaya|ready\s*hai)|"
            r"(?:welcome\s*coupon\s*mil\s*gaya)|"
            r"(?:congratulations.*profile)",
            resolved_reply,
            re.IGNORECASE
        )) and not bool(re.search(
            r"(?:profile\s*(?:banayein|bana\s*lijiye|complete\s*karein|banana\s*hoga|banane\s*ke\s*baad)|download\s*karein)",
            resolved_reply,
            re.IGNORECASE
        ))

        if llm_confirmed_profile:
            state["profile_created"] = True
            state["app_installed"] = True
            state["coupon_sent"] = True
            state["stage"] = "COUPON_SENT"
            did_unlock = True

            hindi_markers = ["kya", "hai", "mujhe", "batao", "chahiye", "ka", "ki", "ke", "nahi", "haan", "se", "bhi", "aapka", "karein", "hain"]
            has_hindi = any(w in resolved_reply.lower() for w in hindi_markers) or any("\u0900" <= ch <= "\u097F" for ch in resolved_reply)
            lang = "hinglish" if has_hindi else "english"

            coupon_delivery = format_coupon_unlock_delivery(
                state.get("package"),
                course_id=course_id,
                language=lang
            )
            resolved_reply = f"{resolved_reply}\n\n{coupon_delivery}".strip()

    # 3. Check if LLM mentioned an explicit coupon code (e.g. in post-unlock turns)
    coupons = kb_loader.get_course_coupons(course_id)
    coupon_codes = [c.get("code") for c in coupons.values() if c.get("code")]
    for code in coupon_codes:
        if re.search(rf"\b{re.escape(code)}\b", resolved_reply, re.IGNORECASE):
            state["profile_created"] = True
            state["app_installed"] = True
            state["coupon_sent"] = True
            state["stage"] = "COUPON_SENT"
            did_unlock = True
            break

    # 4. Anti-Hallucination Sanitizer for Unverified Sessions:
    # If session is NOT verified and was NOT unlocked, ensure NO coupon codes (real or fabricated) are leaked.
    if not did_unlock and not state.get("profile_created"):
        resolved_reply = re.sub(
            r"\*?\b(?:welcome|yoga|kathak|dance|coupon|code|flat|save|off)\d{2,5}\b\*?",
            "welcome coupon",
            resolved_reply,
            flags=re.IGNORECASE
        )
        resolved_reply = re.sub(
            r"(?:coupon\s*code|code)\s*(?:hai|is|:)?\s*[\*\"\']?([A-Z]{3,10}\d{2,5})[\*\"\']?",
            "coupon code profile complete karne ke baad unlock hoga",
            resolved_reply,
            flags=re.IGNORECASE
        )

    return did_unlock, resolved_reply


def sync_state_from_llm_reply(reply: str, state: dict, course_id: str = "yoga") -> bool:
    """
    Detects state change from what the LLM did, NOT what the user said.
    Inspects the LLM's output for [UNLOCK_COUPON] or explicit coupon codes.
    Updates state: profile_created=True, app_installed=True, coupon_sent=True, stage="COUPON_SENT".
    Returns True if coupon was detected/unlocked and state updated, False otherwise.
    """
    did_unlock, _ = resolve_llm_reply_tags(reply, state, course_id=course_id)
    return did_unlock


def is_profile_completed_signal(text: str, state: dict = None) -> bool:
    """
    Detects if user message indicates that they downloaded the app,
    registered, or completed their profile.
    Guards against questions, greetings, or repeat coupon triggers when already sent.
    """
    if not text:
        return False
    t = text.lower().strip()

    # If coupon was already delivered, user is not completing profile again
    if state and state.get("coupon_sent"):
        return False

    # 1. Guard against questions or how-to inquiries (not completion)
    INQUIRY_MARKERS = [
        r"\b(kaise|kese|how|kyun|kya)\b.*?\b(bana|create|kare|kru|download|register|fill|khol)",
        r"\b(karna|krna|karni|krni|banana|banani)\s+h(ai)?\b",
        r"\b(bnalo|banalo|bana\s*do|bna\s*do|kardo|krdo|kar\s*do|kr\s*do)\b",
        r"\bkese\s+kru\b",
        r"\bkaise\s+karein?\b",
        r"\bhelp\s+chahiye\b",
    ]
    if any(re.search(p, t) for p in INQUIRY_MARKERS):
        return False

    # 2. Emphatic assertions
    EMPHATIC_ASSERTION_PATTERNS = [
        r"\b(kar|kr)\s+to\s+(liya|lia|diya|dia)\b",
        r"\bho\s+to\s+(gaya|gya|gayi|gai)\b",
        r"\b(already|pehle\s+se|pehle\s+hi)\s+(created|made|done|completed|registered|downloaded|installed|bana|banali|banayi)\b",
        r"\bmaine\s+to\s+(bana|create)\b",
    ]
    if any(re.search(p, t) for p in EMPHATIC_ASSERTION_PATTERNS):
        return True

    # 3. Standalone past-action completion verbs
    STANDALONE_PAST_VERBS = [
        r"\b(bnali|banali|bna\s*li|bana\s*li|banadi|bna\s*di|bana\s*diya|bna\s*diya|bana\s*liya|banaliya|bna\s*liya|bnaliya)\b",
        r"\b(kardi|krdi|kardiya|krdiya|kar\s*li|kr\s*li|kar\s*diya|kr\s*diya)\b",
        r"\b(ho\s*gaya|hogaya|ho\s*gya|hogya|ban\s*gaya|bangaya|ban\s*gya|bangya|ban\s*gayi|bangayi|ban\s*gai|bangai)\b",
        r"\b(created|completed|registered|setup\s*done|all\s*done)\b",
    ]
    if any(re.search(p, t) for p in STANDALONE_PAST_VERBS):
        return True

    # 4. Direct noun + past-verb semantic combinations
    NOUN_RE = r"(profile|profil|profl|account|acnt|acc|id|details?)"
    PAST_VERB_RE = (
        r"("
        r"create\s*k(ar|r)\s*li|create\s*k(ar|r)\s*liya|create\s*k(ar|r)\s*di|create\s*k(ar|r)\s*diya|"
        r"create\s*kiya|create\s*ho\s*g(aya|ya|yi|i)|created|"
        r"bana\s*li|banali|bna\s*li|bnali|bana\s*diya|banadi|bna\s*diya|bnadi|bana\s*liya|banaliya|bna\s*liya|bnaliya|"
        r"banaya|banayi|bna\s*di|banadi|"
        r"bana\s*chuka|bna\s*chuka|ban\s*chuki|ban\s*chuka|"
        r"ban\s*gayi|bangayi|ban\s*gai|bangai|ban\s*gya|bangya|ban\s*gaya|bangaya|"
        r"kar\s*liya|kr\s*liya|kardiya|krdiya|kar\s*li|kr\s*li|karli|krli|kar\s*di|kr\s*di|kardi|krdi|"
        r"ho\s*g(aya|ya|yi|i)|hog(aya|ya|yi|i)|"
        r"ready|done|complete|completed|setup|set|registered"
        r")"
    )
    if re.search(rf"\b{NOUN_RE}\b.*?{PAST_VERB_RE}", t) or re.search(rf"{PAST_VERB_RE}.*?\b{NOUN_RE}\b", t):
        return True

    # App download / install completion
    APP_NOUN_RE = r"(app|application|sensationz)"
    APP_PAST_VERB_RE = (
        r"(download\s*k(ar|r)\s*li|download\s*k(ar|r)\s*liya|download\s*ho\s*g(aya|ya|yi|i)|downloaded|"
        r"install\s*k(ar|r)\s*li|install\s*k(ar|r)\s*liya|install\s*ho\s*g(aya|ya|yi|i)|installed|"
        r"khol\s*li|open\s*k(ar|r)\s*li)"
    )
    if re.search(rf"\b{APP_NOUN_RE}\b.*?{APP_PAST_VERB_RE}", t) or re.search(rf"{APP_PAST_VERB_RE}.*?\b{APP_NOUN_RE}\b", t):
        return True

    _EXPLICIT_COMPLETION_PHRASES = [
        "profile created", "profile done", "profile complete", "created profile",
        "profile ban gayi", "profile ban gai", "profile bana li", "profile banali",
        "profile bna li", "profile bnali", "profile ready", "profile set",
        "account created", "account ban gaya", "account bana liya", "profile setup",
        "both done", "sab ho gaya", "sab ho gya", "dono ho gaya", "dono ho gya",
        "download kar liya", "download kr liya", "install kar liya", "install kr liya",
        "app done", "downloaded", "installed", "app installed", "app downloaded",
        "setup done", "all done", "done profile created", "profile created done",
        "done created", "yes created", "id bana li", "id banali", "id ban gayi",
        "login kar liya", "login ho gaya", "signup kar liya", "sign up ho gaya",
        "registered", "registered on app", "profile is ready", "profile is done",
    ]
    if any(p in t for p in _EXPLICIT_COMPLETION_PHRASES):
        return True

    # 5. Contextual Affirmations (strictly when in app link stage and profile not yet marked created)
    current_stage = (state.get("stage") if state else "") or ""
    if current_stage in ["APP_LINK_SENT", "READY_FOR_APP_LINK"] and not (state and state.get("profile_created")):
        _AFFIRMATIVE_SIGNALS = [
            "done", "yes", "haan", "haa", "han", "ji haan", "ji han", "bilkul",
            "yes done", "haan done", "ok done", "done done", "kar diya", "kardiya",
            "kr diya", "krdiya", "kar li", "krli", "ho gaya", "hogaya", "ho gya", "hogya",
            "ban gaya", "bangaya", "ban gayi", "bangayi", "bnali", "banali", "bna li", "bana li",
            "bna di", "banadi", "kardi", "krdi"
        ]
        words = re.findall(r"\w+", t)
        if len(words) <= 4 and any(w in words for w in ["done", "yes", "haan", "bilkul"]):
            return True
        if any(p in t for p in _AFFIRMATIVE_SIGNALS) and len(words) <= 4:
            return True

    return False


async def extract_and_update_slots(phone: str, text: str, chat_history: list = None) -> dict:
    """
    Analyzes incoming user message using semantic extraction,
    and updates funnel state without fragile hardcoded regexes.
    """
    state = await get_user_state_async(phone)
    state["follow_up_count"] = 0

    from src.core.intent_classifier import extract_intent_and_state_changes
    from src.core import kb_loader
    from src.core.coupons import normalize_package_name

    extraction = await extract_intent_and_state_changes(text, state=state, history=chat_history)

    active_course = state.get("course")
    if extraction.get("selected_course"):
        cand_course = extraction["selected_course"].lower()
        if kb_loader.course_exists(cand_course):
            state["course"] = cand_course
            active_course = cand_course

    if active_course and extraction.get("selected_package"):
        pkg = normalize_package_name(extraction["selected_package"], course_id=active_course)
        if pkg:
            state["package"] = pkg
            course_pkgs = kb_loader.get_valid_packages(active_course)
            state["fee"] = course_pkgs.get(pkg, state.get("fee"))

    if active_course and extraction.get("selected_timing"):
        detected_t, _, _ = detect_timing_from_text(extraction["selected_timing"], course_id=active_course)
        state["timing"] = detected_t or extraction["selected_timing"]

    if extraction.get("wants_trial"):
        state["wants_trial"] = True

    app_stated = extraction.get("app_installed_stated", "unmentioned")
    if app_stated == "confirmed":
        state["app_installed"] = True
    elif app_stated == "denied":
        state["app_installed"] = False

    profile_stated = extraction.get("profile_created_stated", "unmentioned")
    if profile_stated == "confirmed":
        state["profile_created"] = True
        state["app_installed"] = True
        state["stage"] = advance_stage(state.get("stage", "NEW"), "PROFILE_COMPLETED")
    elif profile_stated == "denied":
        state["profile_created"] = False

    # Funnel stage progression based on slots
    if state.get("timing") and state.get("package"):
        state["stage"] = advance_stage(state["stage"], "READY_FOR_APP_LINK")
    elif state.get("timing"):
        state["stage"] = advance_stage(state["stage"], "TIMING_SELECTED")
    elif state.get("package"):
        state["stage"] = advance_stage(state["stage"], "PACKAGE_SELECTED")

    await save_user_state_async(phone, state)
    return state
