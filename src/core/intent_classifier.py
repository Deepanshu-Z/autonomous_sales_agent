"""
intent_classifier.py — Two-Step Semantic Extractor (Silent Structured JSON).

Reads incoming customer messages in any language, dialect, or script (Hindi, Hinglish, English, Tamil, etc.)
and extracts pure semantic state changes and customer intent WITHOUT fragile hardcoded regexes.
"""

import os
import re
import json
from typing import Optional, Dict, Any
from dotenv import load_dotenv
from langchain_core.messages import SystemMessage, HumanMessage
from src.state.payment_status import is_payment_verified

_local_env = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".env")
load_dotenv(_local_env)
load_dotenv()

_classifier_llm = None


def _get_classifier_llm():
    """Lazy-initialize a lightweight LLM for fast, accurate structured extraction,
    routed through OpenRouter when configured, with OpenAI fallback."""
    global _classifier_llm
    if _classifier_llm is None:
        from src.services.llm import build_llm
        _classifier_llm = build_llm("extractor", temperature=0, timeout=22, max_retries=0)
    return _classifier_llm


# ── 1-on-1 requests: the one deliberate regex in this module ──────────────────
# The model flagged "Yes", "need demo class" and "choose instructor for me" as 1-on-1 and switched the bot off
# (11 of 13 replies were wrong), so only the customer's own typed words decide. The model is not asked about it.
_REPLY_QUOTE = re.compile(r'\[Replying to:\s*".*?"\]', re.DOTALL | re.IGNORECASE)  # may sit mid-text in a batched burst
_ONE_ON_ONE = re.compile(  # 1-1, 1:1, 1 on 1, 1on1, 1 to 1, one-one, one on one, one to one, one2one
    r"(?<![\w.:/-])"  # not inside 11-12, "anyone to one"
    r"(?:(?:1|one)(?:\s*[-:]\s*|\s*-?\s*(?:on|to)\s*-?\s*)(?:1|one)|one\s*2\s*one|one\s+one(?=\s+(?:class|session)))"
    r"(?!\w|[.:/-]\d)"  # not 1-1.30 or 1-1-2026
    r"(?!\s*(?:ghant|hour|baje|bje|am\b|pm\b|din|day|week|month|mahin|video|bhej|karke))"  # "1-1 ghanta" = 1 hour each
    r"(?!\s*(?:nahi|nahin|nhi)(?:\s+chahiye|\s*[.,!]|\s*$))"  # "1 to 1 nahi"
    r"|वन\s*-?\s*(?:टू|टु|ऑन)\s*-?\s*वन",
    re.IGNORECASE,
)
_PERSONAL_CLASS = re.compile(
    r"\b(?:personal|private|individual)\s+(?:online\s+)?(?:(?:dance|yoga|kathak|music|guitar)\s+)?"
    r"(?:class(?:es)?|session|coach|trainer|teacher|tutor|tuition|training|coaching|yoga|dance)\b"
    r"|पर्सनल\s*क्लास",
    re.IGNORECASE,
)
_GROUP_WORD = re.compile(r"\b(?:group|grp|grouo)|ग्रुप", re.IGNORECASE)
_EITHER_WORD = re.compile(r"\b(?:or|ya)\b|(?<![ऀ-ॿ])या(?![ऀ-ॿ])", re.IGNORECASE)
_REFUSED_BEFORE = re.compile(
    r"\b(?:(?:don'?t|do not)\s+(?:want|need)|not interested in|no need (?:of|for))\s+(?:(?:a|an|any|the)\s+)?$",
    re.IGNORECASE,
)


def is_one_on_one_request(text: str) -> bool:
    """True when the customer's own words ask for a 1-on-1 / personal class.
    "Is it group or 1-on-1?" is False on purpose: they may take the group class, so the bot keeps talking."""
    t = _REPLY_QUOTE.sub(" ", text or "").strip()
    if _GROUP_WORD.search(t) and _EITHER_WORD.search(t):
        return False
    match = _ONE_ON_ONE.search(t) or _PERSONAL_CLASS.search(t)
    return bool(match) and not _REFUSED_BEFORE.search(t[:match.start()])


# ── Instagram / Facebook DMs: only course enquiries get a sales reply (WhatsApp never calls this) ────
DM_INTENTS = ("course", "greeting", "team", "hr", "spam", "ignore")

_DM_INTENT_PROMPT = """You sort customer messages sent to Sensationz, which sells live online classes (yoga, kathak, dance, Zumba, guitar, keyboard, music, drawing, acting, spoken English, face yoga) and runs events such as Kathak Utsav.

Judge the LATEST message by its meaning, in any language, script or spelling. The earlier turns are context only: a short reply to something we asked is an answer to it.

First: asking us to stop messaging, or saying they are not interested, is always "course", because our assistant records the opt-out.
Otherwise pick the first that fits:

"hr" - the person asks us for work, or says they want to teach or train here, not to learn:
- asks about a job, vacancy, internship, hiring or teaching opportunity at Sensationz, sends or offers a CV, or says they want to teach, train or work with us
- a staff-only matter: salary, resignation, experience letter, or asks for the HR contact
It is NOT "hr" when they only say what they do or know: their job, workplace or profession (nurse, teacher, instructor, "I work in a shop"), that they have no job, when they are free, or that they already know the subject. That is an answer or a reason, so "course". Also not "hr": a job or interview named as the reason to learn, a government-job or salary question about what a course leads to, "how much pay" about our fees, or who teaches our classes. Wanting to LEARN is never "hr". If unsure, never "hr".

"team" - a person on our team must handle it:
- says they are already our student, or joined, renewed or extended earlier
- an existing student about their classes or account: class link, recordings, photos, certificate, batch change, missed class, classes not showing
- anything about our events or competitions such as Kathak Utsav: taking part, tickets, results, photos
- a complaint, anger, a refund demand, or money taken with nothing received
- asks to be called or to talk to a person, or asks for our phone number
"course" - anything about joining our classes, or about Sensationz itself:
- courses, a course name on its own, fees, offers, timings, trial or demo, videos, teachers, how classes work, the app, one-to-one classes, also a class we may not teach
- says our price is lower in our app, website, an ad or for someone else, that we ask for more, or asks for a better price or extra offer, even when annoyed or calling it cheating
- paying, a payment that failed or will not go through, or asking for the payment link or QR again
- where we are, who we are, whether we are genuine, which language classes are in
- an answer to something we asked, however short: yes or no, a choice, a time such as "morning", their name, phone number or email, "done", "I paid", or something about themselves that answers it (their work, when they are free, where they live)
- ok, thanks, hmm or "will check" in a chat about joining a class
"greeting" - only an actual hello (hi, hello, namaste, good morning) that answers nothing and asks nothing. "ok", "ji", "hmm", "thanks" and random letters are not greetings
"spam" - clearly unwanted, whatever else the message says:
- asks us to like, follow, follow back, subscribe, vote, share or comment, or to visit their page or channel
- promotes their own page, channel, video, product or service: marketing, followers or likes for sale, business, collaboration or partnership offers, and their follow-ups
- wants to be friends or to chat, flirts, looks for a date or a girl, sexual or abusive messages, a link unrelated to our classes, a scam, crypto or lottery, a chain message
Asking about OUR page, videos or channel ("do you have a YouTube channel?", "can I follow you for updates?") is a question about us: "course".
"ignore" - needs no answer, but is not spam:
- a compliment or thank-you about our posts, videos or events, with no question
- only emoji, text with no meaning, or a message clearly meant for someone else

If it could reasonably be about joining a class, answer "course".
Reply with JSON only: {"intent": "course|greeting|team|hr|spam|ignore", "language": "<language of the latest message, e.g. English, Hinglish, Hindi, Tamil>"}"""

_DM_STAGE_NOTES = {
    "paid": "This person has PAID for a class, so they are an existing student: anything about their classes or payment "
            'is "team". Only giving the Gmail or mobile number we asked for, or asking about joining ANOTHER class, is "course".',
    "qr_pending": "We sent this person a payment QR and they have not paid yet. Anything about paying, including a "
                  'payment that failed or did not go through, is "course": our assistant handles payments. Only a refund '
                  'demand, anger or a request to be called is "team".',
}


async def classify_dm_async(text: str, history: Optional[list] = None, stage: str = "") -> tuple:
    """(intent, language) of an Instagram / Facebook DM. ("course", "") if the model fails: the AI answers as before."""
    turns = "\n".join(  # the tail of each turn: that is where our question is
        f"{'Them' if t.get('role') == 'user' else 'Us'}: {str(t.get('content') or '')[-300:]}"
        for t in (history or [])[-6:]
    )
    context = f"{_DM_STAGE_NOTES.get(stage, '')}\nEarlier turns:\n{turns or '(none)'}\n\nLATEST message:\n{text[:1500]}"
    try:
        response = await _get_classifier_llm().ainvoke(
            [SystemMessage(content=_DM_INTENT_PROMPT), HumanMessage(content=context)]
        )
        data = json.loads(response.content.strip().strip("`").removeprefix("json"))
        intent = str(data.get("intent") or "").strip().lower()
        if intent in DM_INTENTS:
            return intent, str(data.get("language") or "")
    except Exception as exc:
        print(f"[intent_classifier] DM intent check failed, treating as a course enquiry: {type(exc).__name__}: {exc}")
    return "course", ""


def _empty_flags() -> Dict[str, Any]:
    """
    Safe fallback for extractor failure.
    Guarantees silent failure, not silent corruption:
    If the extractor errors or returns garbage, it becomes a safe no-op turn
    rather than wrongly flipping someone's confirmed/unconfirmed state.
    """
    return {
        "app_installed_stated": "unmentioned",
        "profile_created_stated": "unmentioned",
        "selected_timing": None,
        "timing_period": None,
        "numbers_not_timing": False,
        "time_is_reference_only": False,
        "language_unclear": False,
        "wants_trust_proof": False,
        "selected_teacher": None,
        "selected_days": None,
        "selected_package": None,
        "selected_course": None,
        "wants_trial": False,
        "wants_demo_video": False,
        "wants_app_link": False,
        "requests_qr": False,
        "requests_human_agent": False,
        "wants_phone_call": False,
        "is_coupon_requested": False,
        "is_disinterested": False,
        "is_complaint_or_refund": False,
        "is_out_of_scope": False,
        "preferred_start_date": None,
        "wants_stop_messaging": False,
        "wants_one_on_one": False,
        "wants_hr": False,
        "spam_signal": "none",
        "customer_intent": "QUESTION",
        "question_summary": None,
        "detected_language": "English",
        "explicit_language_request": None,
        "wants_resend_video": False,
        "claims_payment_or_enrollment": False,
        "cannot_access_classes": False,
        "wants_schedule_change": False,
        "wants_other_price": False,
        "other_price_amount": None,
        "other_price_is_listed": False,
        "timing_ambiguous": False,
        "ambiguous_hour": None,
        "ambiguous_timing_candidates": None,
        "timing_resolution_status": "NONE",
        "timing_selection_attempted": False,
        "requested_start_24h": None,
        "requested_end_24h": None,
        "requested_timing_period": None,
        "wants_demo": False,
        "wants_app_guide": False,
        "wants_app_video_guide": False,
        "wants_trial_guide": False,
        "wants_trial_video_guide": False,
        "unoffered_type": None,
        "unoffered_value": None,
        "unoffered_timing_mentioned": None,
        "conversation_summary": None,
    }


EXTRACTOR_SYSTEM_PROMPT = """You are a silent, highly accurate Semantic State Extractor for a WhatsApp course sales assistant.
Your job is ONLY to analyze the customer's message and determine what state changes, confirmations, or intents occurred.
You NEVER write customer-facing replies. You output ONLY valid, strict JSON.

LANGUAGE & SCRIPT AGNOSTIC:
Customers write in English, Hindi (Devanagari or Hinglish/Latin script), or other Indian languages with informal phrasing, typos, or slang.
Judge by SEMANTIC MEANING, NEVER by exact keyword presence.

EXTRACTION FIELDS:

1. "app_installed_stated":
   - "confirmed": Customer states/confirms they downloaded or installed the Sensationz App ("download kar liya", "install ho gaya", "app to ho gaya", "downloaded", "installed", "done app").
   - "denied": Customer states they have NOT downloaded it ("nahi kiya", "haven't downloaded", "app download nahi kiya").
   - "unmentioned": Not stated.

2. "profile_created_stated":
   - "confirmed": Customer states/confirms they created their profile, account, or finished signup ("profile bana li", "done", "yes done", "banadi", "created", "account ban gaya", "sab kar diya", "haan ho gaya", "krlia"). Note: If the customer replies "done", "yes", or "krlia" after the bot asked them to create their profile or install the app, this is "confirmed".
   - "denied": Customer states they have NOT created their profile or skipped it ("profile abhi nahi", "profile skip kar diya", "profile nahi banayi", "haven't done profile yet").
   - "unmentioned": Not stated.
   - CRITICAL NEGATIVE GUARD: If customer says "paid", "payment done", "paise bhej diye", or "fees bhar di", this is a PAYMENT CLAIM, NOT profile creation! Set profile_created_stated to "unmentioned" unless they explicitly mentioned app profile/signup.

CRITICAL PARTIAL / NEGATION RULE:
If customer says "app to ho gaya but profile abhi nahi" -> app_installed_stated: "confirmed", profile_created_stated: "denied".
If customer says "nahi abhi tak nahi kiya" -> app_installed_stated: "denied", profile_created_stated: "denied".

3. "selected_timing":
   - Batch timing explicitly and definitively chosen by the user from the Allowed Canonical Batch Timings in context.
   - You MUST translate and map colloquial or informal timing references (e.g. "morning 7 am", "shaam 6 baje", "7-8", "6 to 7 evening", "12-1", "10-11") directly to the exact matching canonical batch timing string from the Allowed Canonical Batch Timings in context (e.g. "7:00 AM to 8:00 AM", "6:00 PM to 7:00 PM", "12:00 PM to 1:00 PM", "10:00 AM to 11:00 AM").
   - COLLOQUIAL & BARE TIMINGS INTELLIGENCE:
     * Numbers with colloquial Hindi/Hinglish hour markers like "7bje", "7 baje", "6 baje", "8 baje", or bare numbers like "7", "6", "8" refer to that specific clock hour.
     * Check the Allowed Canonical Batch Timings for the active course:
       • If that hour exists in BOTH Morning and Evening (for example, Yoga has BOTH "7:00 AM to 8:00 AM" and "7:00 PM to 8:00 PM"):
         - The hour IS OFFERED, but AMBIGUOUS.
         - The brain is STRICTLY FORBIDDEN from marking it as unoffered_type: "TIMING"!
         - Set "timing_ambiguous": true.
         - Set "selected_timing": null.
         - Set "customer_intent": "TIMING_SELECTION".
         - Set "unoffered_type": null, "unoffered_value": null, and "unoffered_timing_mentioned": null.
         - Set "question_summary": "Customer selected 7 o'clock; ask them whether they prefer Morning 7:00 AM to 8:00 AM or Evening 7:00 PM to 8:00 PM."
       • If that hour exists in ONLY ONE slot in the course schedule:
         - Automatically resolve and map directly to that exact canonical slot string.
         - Set "timing_ambiguous": false.
         - Set "unoffered_type": null.
       • If that hour does NOT exist at all in the Allowed Canonical Batch Timings in either AM or PM :
         - Set "selected_timing": null, set "timing_ambiguous": false, set "unoffered_type": "TIMING", set "unoffered_value" to the requested timing, and set "customer_intent": "QUESTION".
   - PERIOD CLARIFICATION & BROAD PERIOD RULE (MULTILINGUAL):
     * CASE A: If 'Pending Ambiguous Timing Hour' is set in context (or the assistant just asked to choose between Morning and Evening for a specific hour):
     * When the customer responds with their period preference in ANY language, script, dialect, typo, or slang (e.g. English "morning", "evening", "am", "pm", Hindi/Hinglish "subah", "sbh", "sbh ka", "subha", "sawere", "savere", "mrng", "morng", "shaam", "sham", "sham ka", "raat", Bengali "shokal", Tamil "kaalai", Telugu "udayam", Marathi "sakali", Gujarati "savare", etc.):
       • Immediately resolve and map it to the corresponding canonical slot for that pending hour from Allowed Canonical Batch Timings (for example, if pending hour is 7: "sbh" -> "7:00 AM to 8:00 AM", "sham" -> "7:00 PM to 8:00 PM").

       • Set "selected_timing" to that exact canonical string.
       • Set "timing_ambiguous": false, "ambiguous_hour": null, "customer_intent": "TIMING_SELECTION".
       • Set "unoffered_type": null, "unoffered_value": null.
     * CASE B: If NO pending ambiguous hour is set in context, and the customer asks for or mentions a broad period WITHOUT any clock number (e.g. "subah ka batch", "sbh", "subah", "morning", "shaam", "evening", "afternoon", "dopahar"):
       • Broad periods contain multiple distinct batches. You are STRICTLY FORBIDDEN from guessing, picking, assuming, or auto-assigning an exact hourly slot (such as 5:00 AM)!
       • Set "selected_timing": null.
       • Set "requested_timing_period" to that period (e.g. "Morning", "Evening", "Afternoon").
       • Set "requested_start_24h": null and "requested_end_24h": null (NEVER invent hours).
       • Set "customer_intent": "TIMING_SELECTION".
       • Set "timing_ambiguous": false.


   - Output ONLY the exact matching canonical string from the Allowed Canonical Batch Timings list, or null.
   - Also return the customer's requested interval independent of the catalog:
     "requested_start_24h" and "requested_end_24h" as zero-padded HH:MM strings,
     or null when no numeric time/range was stated. Return the requested period
     in "requested_timing_period" using the period name from the catalog slot
     (for example Morning, Afternoon, or Evening), or null. Never substitute a
     nearby catalog batch into these fields.
   - CRITICAL UNAVAILABLE / UNOFFERED TIMING GUARD:
     • If the customer asks for, selects, or mentions a timing that is NOT in the Allowed Canonical Batch Timings (for example, "3", "3pm", "3:00", "11-12", "11 to 12", "2 to 3", "9 pm", or any unlisted hour), set selected_timing to null!
     • NEVER guess, invent, snap, or substitute an unoffered timing to an adjacent or nearby slot (e.g. NEVER convert "11-12" to "12:00 PM to 1:00 PM", and NEVER convert "3" to "6:00 AM to 7:00 AM")!
     • When the customer gives an unoffered timing, set selected_timing to null, set unoffered_type to "TIMING", set unoffered_value to the requested timing (e.g. "3:00" or "11-12"), set unoffered_timing_mentioned to the requested timing, and set customer_intent to "QUESTION".
   - CRITICAL NEGATIVE GUARD: Set to null if the customer is asking a general question, expressing doubt, or asking about schedule flexibility or switching batches (e.g. "1 week morning and 1 week evening", "can I switch timing?", "subah aur shaam dono chalega?", "timing change ho sakti hai kya?", "is this ok?"). In these cases, customer_intent is "QUESTION" and selected_timing MUST BE null!

4. "selected_package":
   - Package duration definitively chosen by the user in ANY language, script, or dialect worldwide (e.g. English "1 month", "m3", "3m", Hindi "1 महीना", "3 mahine", Tamil "3 மாதங்கள்", Malayalam "3 മാസം", Telugu "మూడు నెలలు", Spanish "tres meses", etc.).
   - CRITICAL MULTILINGUAL RULE: Package durations in ANY language or script that correspond to 1 Month, 3 Months, 6 Months, or 1 Year are 100% OFFERED canonical packages! You MUST translate and map it directly to the exact canonical string from Allowed Canonical Packages (e.g. "1 Month", "3 Months", "6 Months", "1 Year"), set "customer_intent" to "PACKAGE_SELECTION", and set "unoffered_type" to null! NEVER mark an allowed package in another language as "unoffered_type: PACKAGE"!
   - You MUST translate and map it directly to the exact matching canonical package string from the Allowed Canonical Packages in context (e.g. "1 Month", "3 Months", "6 Months", "1 Year").
   - Output ONLY the exact canonical English string from the allowed list, or null. NEVER output foreign language text or unlisted intervals.
   - CRITICAL UNAVAILABLE / UNOFFERED PACKAGE GUARD:
     • If customer asks for, selects, or mentions a duration or package NOT in Allowed Canonical Packages (e.g. "2 years", "2 yearly", "2 months", "15 days", "6 weeks", "lifetime"), set selected_package to null!
     • NEVER guess, invent, round, snap, or substitute an unoffered package to an allowed package (e.g. NEVER convert "2 yearly" or "2 years" to "1 Year")!
     • Set unoffered_type to "PACKAGE", set unoffered_value to the requested duration (e.g. "2 Years"), and set customer_intent to "QUESTION".
   - CRITICAL NEGATIVE GUARD: NEVER extract "1 week", "2 days", or arbitrary intervals as a package! Sensationz only offers packages listed in the course catalog. Set to null if the customer is asking a question or expressing doubt.

5. "selected_teacher":
   - Specific instructor or teacher definitively chosen, preferred, or requested by the user (e.g. "madhuri mam", "madhuri ji", "madhuri", "sneha", "mradula", "parul mam", "monika mam", "anamika mam", "aditi").
   - You MUST translate and map colloquial or informal teacher references directly to the exact matching canonical teacher name from the Allowed Canonical Instructors in context (e.g. "madhuri mam" -> "Ms. Madhuri", "kratika" -> "Kratika Gontiya", "sneha" -> "Sneha Maurya", "vibha" -> "Vibha Mittal").
   - Output ONLY the exact canonical string from the allowed list, or null. NEVER invent unlisted names.
   - CRITICAL UNOFFERED INSTRUCTOR GUARD:
     • If customer asks for, selects, or mentions an instructor who does not conduct the active course (e.g. "Deepanshu", "Rahul"), set selected_teacher to null!
     • Set unoffered_type to "TEACHER", set unoffered_value to the requested instructor name, and set customer_intent to "QUESTION".
   - CRITICAL NEGATIVE GUARD: Set to null if the customer is asking a general informational question about teachers (e.g. "who teaches?", "teachers kaun hain?", "faculty details", "who is the teacher for 5pm?"). In these cases, customer_intent is "QUESTION" and selected_teacher MUST BE null!

6. "selected_days":
   - Specific batch/class days definitively chosen, preferred, or requested by the user from the Allowed Canonical Batch Days in context (e.g. "Tuesday/Thursday", "Saturday/Sunday", "Wednesday/Friday", "Monday to Friday", "weekend", "weekdays", "Tue/Thu", "Sat/Sun").
   - DAY SHORTHAND & CHAT ABBREVIATIONS INTELLIGENCE:
     * "ss", "s-s", "s/s", "sat sun", "sat-sun", "weekend" -> "Saturday/Sunday"
     * "tt", "t-t", "t/t", "tue thu", "tue-thu" -> "Tuesday/Thursday"
     * "wf", "w-f", "w/f", "wed fri", "wed-fri" -> "Wednesday/Friday"
     * "mf", "m-f", "mon fri", "mon-fri", "weekdays" -> "Monday to Friday"
   - Output ONLY the canonical string from Allowed Canonical Batch Days (e.g. "Tuesday/Thursday", "Saturday/Sunday", "Wednesday/Friday", "Monday to Friday"), or null.

7. "selected_course":
   - Course mentioned by user ("yoga", "face yoga", "kathak", "western dance", "zumba", "music", "guitar", "singing", "drawing", "acting", etc.), else null.
   - If an Active Course is set, return null unless the customer names a DIFFERENT course. Generic words like "dance", "class", "course" refer to the Active Course (e.g. Active Course kathak + "how many days dance conduct?" -> null).
   - CRITICAL UNOFFERED COURSE GUARD:
     • If customer asks for an unoffered course type or style not offered by Sensationz (e.g. "prenatal yoga", "swimming", "karate"), set selected_course to null!
     • Set unoffered_type to "COURSE", set unoffered_value to the requested course name, and set customer_intent to "QUESTION".

8. "wants_trial":
   - boolean: true if the customer, in ANY language or script, wants to try/attend a trial, free, sample or one-time LIVE class before committing (e.g. "free trial chahiye", "can I get a trial session", "trial class attend karni hai", "can I try one class first"), OR explicitly asks about a 1-week / short-term pass. Judge by MEANING in whatever language the customer writes — never by keywords.
   - Choosing or asking about batch days / class schedule is NEVER a trial request: "weekend batch", "Saturday Sunday", "sat sun", "weekdays", "Tue/Thu", "how many days a week" are DAY_SELECTION / QUESTION with "wants_trial" = false. Only true when the same message also asks to try a class first.
   - Sensationz has no free trials any more; this flag only means "the customer wants to try the classes", which triggers the paid 1 Week Pass offer.
   - ALSO true when the customer asks whether the trial / demo class / 1 Week Pass is paid or free, objects that it costs money, or pushes back on the pass price, in ANY language (e.g. "even trial is paid?", "trial bhi paid hai?", "why pay just to try?"). They are still talking about trying the classes first. Objections to the price of the regular packages are NOT this.
   - WATCH vs ATTEND (judge by meaning, in any language): if the customer only wants to SEE/WATCH something (a sample video, recording, preview, teacher reel, how classes are taught), set "wants_trial" = false and "wants_demo_video" = true. But if the customer wants to ATTEND / TAKE / TRY a live class first, OR asks whether demo / trial / free / sample classes are offered or available, set "wants_trial" = true and "wants_demo_video" = false EVEN IF they call it a "demo class" or "demo" (e.g. "I want to take a demo class first", "are demo classes available?", "demo class lena hai", "pehle ek class try karni hai"). Only if it is truly impossible to tell watching from attending, set BOTH true.

8a. "wants_demo_video":
   - boolean: true if customer wants to WATCH/SEE a "demo video", "sample video", "demo dikhao", asks to see a class video, live class recording, instructor demo, sample preview, or simply wants to see how classes are taught before enrolling (e.g. "demo class", "demo chahiye", "sample video", "sample class", "pls give demo class", "I want to see", "want to see", "videos of dance class", "send video", "class video", "dekhna hai", "kaisa hota hai", "demo video", "teacher preview", "demo dikhao", "teaching video", "video bhejo", "plz send video", "preview").
   - When true, set customer_intent = "QUESTION" and set question_summary = "Request to see class/instructor preview video".

8b. "wants_app_link":
   - boolean: true if customer asks to receive or resend the app download link or website link, OR chooses/taps an app store platform button (e.g. "android app", "ios app", "app link", "download link", "play store", "app store", "send link", "link bhejo", "link do", "konsi app", "which app"). Otherwise false.

8c. "requests_qr":
   - boolean: true if customer wants to pay online, asks how to pay, asks for UPI QR code, payment scanner, or payment link (e.g. "pay online", "payment qr", "send qr", "scanner bhejo", "payment link", "how to pay", "kahan pay karein", "upi id bhejo"). Otherwise false.
   - WHEN "Payment QR Already Sent" in the session context is yes: set true ONLY if the LATEST message itself asks for the QR / link / UPI details again, says they did not receive it, cannot find or scan it, or asks how to pay. Judge by meaning in any language. Set FALSE (and never "PAYMENT_REQUEST") for acknowledgements ("ok", "yes", "done", "will pay soon", "pay tomorrow"), thanks, and any other question (start date, class type, timings, proof) even if the bot's previous message mentioned the QR.

9. "requests_human_agent":
   - boolean: true ONLY if customer explicitly requests a human agent or coordinator to take over the chat ("agent", "human", "talk to human in chat", "representative").
   - NEGATIVE GUARD: If customer asks to speak on the phone, connect on a call, or asks for phone numbers to call, do NOT set this to true — set "wants_phone_call" to true instead!
   - NEGATIVE GUARD: DO NOT set to true for general help words or button responses ("help me", "need help", "yes help me", "madad chahiye", "guide me", "kya karna hai", "help with coupon", "help with app"). Those are informational queries, NOT human escalation!

9b. "wants_phone_call":
   - boolean: true ONLY if customer explicitly wants to connect on a phone call, speak over the phone, asks for phone numbers to call, or asks someone to call them on phone (e.g. "call pe baat karni hai", "can we talk on call?", "give phone number", "call me", "phone number do", "call pe samjha do", "phone support", "contact number", "call karo", "phone karo", "talk on phone"). Otherwise false.

9c. "wants_hr":
   - boolean: true ONLY if the LATEST message is the person wanting to WORK for Sensationz or needing our HR: a job, vacancy, internship or hiring question, sending or offering a CV/resume, wanting to teach, train or be an instructor at Sensationz, a staff-only matter (salary, resignation, experience letter), or asking for the HR contact. Judge by meaning in any language. E.g. "I want to teach at your academy", "any vacancy for yoga teachers?", "main sikhana chahti hun" (I want to teach), "kya aap teachers hire karte hain?", "teaching opportunities?".
   - NEGATIVE GUARD: wanting to LEARN is never HR. Only saying what they do or know is NOT HR: their job, workplace or profession ("I'm a nurse", "I work in a shop", "I am a yoga instructor myself"), having no job, when they are free. Also NOT HR: questions about our teachers (who teaches, qualifications, experience, changing teacher), teacher-training or job-oriented courses, placement, a government-job or salary question about what a course leads to, "how much pay" about our fees, or a job/interview named only as the reason for learning or as why they are busy ("evening batch, I work in a company", "spoken English for interviews"). If unsure, false.

10. "is_coupon_requested":
   - boolean: true if customer explicitly asks to receive, see, or apply their coupon code ("coupon code bhejo", "code kya hai", "discount code", "coupon do", "where is my coupon").

11. "is_disinterested":
    - boolean: true if the customer refuses, declines, rejects, or signals they will NOT enroll.
    - Includes BOTH explicit and CONTEXTUAL/IMPLICIT refusals:
      • Explicit: "not interested", "nahi chahiye", "cancel", "don't message", "nahi lena", "rehne do" (standalone rejections only).
       • CONTRASTIVE SELECTION GUARD (MANDATORY): If the customer says "no" as part of a correction, preference update, or slot selection (e.g. "no i want 5pm", "no 6pm", "no, evening please", "no 1 month", "no change to 5pm", "nahi shaam ko", "nahi dusra timing chahiye"), this is a TIMING/PACKAGE/TEACHER SELECTION, NOT disinterest! "is_disinterested" MUST be false, and "customer_intent" must be the corresponding selection intent (e.g. "TIMING_SELECTION")!
      • FUTURE START DATE GUARD (CRITICAL): If the customer expresses a desire to join or start from a future date/time (e.g. "next month se karunga", "1st Dec se start karna hai", "agle mahine se", "next week se"): This is a HIGH PURCHASE INTENT ENROLLMENT, NOT disinterest! "is_disinterested" MUST be false!
      • Contextual: Customer explicitly states that an unmet requirement is a dealbreaker preventing enrollment, ONLY AFTER having been informed of our policy (e.g. "then I won't join", "offline nahi hai to rehne do", "fixed schedule nahi ho payega mujhse, cancel karo").
      • Context-aware: If the PREVIOUS AI MESSAGE informed the customer of a policy limitation (e.g. no flexible timings, online only, fixed schedule) AND the customer now expresses dissatisfaction with that limitation or says "no" / declines — this IS disinterest.
      • QUESTION-ANSWER ADJACENCY RULE (CRITICAL): When the AI in the recent transcript asks why the customer is hesitating, declining, or what is holding them back (e.g. "Aapko kya cheez rok rahi hai? Timing, fees, ya kuch aur?"), and the customer answers with an objection topic or obstacle (e.g. "timings", "timing", "fees", "price", "paise", "schedule", "offline", "subah nahi ho payega", "busy", "cost"):
        This is the customer ANSWERING the objection question! Set "is_disinterested" = true, set "customer_intent" = "DISINTEREST", and set "question_summary" = null! NEVER classify this as "QUESTION" or as a request to see timings/fees!
    - NEGATIVE GUARD: Do NOT set to true for pure informational questions, timing inquiries, or schedule flexibility questions ("timing kya hai?", "fees kitni hai?", "flexible timings", "subah shaam alag timing ho sakti hai?", "can I change batches?") without an explicit rejection/cancellation signal.

11b. "wants_stop_messaging":
    - boolean: true if the customer indicates, asks, demands, or expresses annoyance/irritation about receiving messages and wants us to STOP sending messages, stop texting them, leave them alone, remove their number, or stop disturbing/spamming them in ANY language, slang, or phrasing (e.g., "stop sending msg", "pls don't text", "msg mat bhejo", "irritate mat karo", "bar bar message kyu kar rahe ho", "leave me alone", "band karo ye messages", "unsubscribe", "remove my number", "dimag mat kharab karo", "shanti se jeene do", "stop", "don't message").
    - Evaluated strictly by SEMANTIC MEANING in any language (English, Hindi, Hinglish, regional, typos).
    - When true:
      • Set "customer_intent" = "STOP_MESSAGING".
      • Set "is_disinterested" = true.

12. "is_complaint_or_refund":
    - boolean: true if customer demands a refund, threatens legal/police action, or angrily accuses fraud/scam. (A calm question or doubt about whether Sensationz is genuine/registered is NOT a complaint: use "wants_trust_proof" for it.)

12b. "is_out_of_scope":
    - boolean: true if the customer's message asks about programming/coding, software code, syntax errors (e.g. Python, JavaScript, Hello World), mathematics, science, homework, medical diagnosis, recipes/cooking, politics, news, trivia, general world knowledge, or treats this bot as a general-purpose AI / search engine (ChatGPT, Siri, Google).
    - CLOSED-WORLD ACADEMY DOMAIN: Sensationz Academy strictly offers Performing Arts & Dance courses (Dance, Yoga, Kathak, Western Dance, Zumba, Music, Guitar, Singing, Acting, Drawing). Anything outside our courses, batches, admissions, trial, app, and fees is strictly OUT OF SCOPE. Otherwise false.

13. "customer_intent":
    Must be EXACTLY ONE of:
    - "STOP_MESSAGING": Customer expresses annoyance/irritation or explicitly asks/demands to stop receiving messages, stop texting them, leave them alone, unsubscribe, or remove their number. When assigned, set "wants_stop_messaging" = true and set "is_disinterested" = true.
    - "OUT_OF_SCOPE": Customer is asking an off-topic or general knowledge question completely unrelated to Sensationz Performing Arts Academy (e.g. coding/programming, syntax errors, recipes, general trivia, homework, jokes, medical advice, politics, general AI tasks). When assigned, set "is_out_of_scope" = true and set "question_summary" = "Off-topic query about [topic]".
    - "QUESTION": Customer is asking an informational question or inquiring about schedule/policies (e.g. "kathak b sikhate ho ?", "fees kitni hai?", "timing kya hai?", "flexible timings", "can I switch batch?", "how to apply?", "what is syllabus?").
      • CRITICAL NEGATIVE GUARD (OBJECTION ANSWERING): If the AI in the recent transcript asked what is holding the customer back, why they are hesitating, or asked if it's timing or fees (e.g. "kya cheez rok rahi hai? Kya timing, fees...?"), and the customer answers by naming an obstacle/topic (e.g. "timings", "timing", "fees", "price", "paise", "cost", "offline", "subah"), this is an OBJECTION REASON ("DISINTEREST"), NOT A "QUESTION"! NEVER output "QUESTION" when the customer is naming what is holding them back!
    - "COURSE_SELECTION": Customer says which course they want to learn or join, or wants to change to another course (e.g. "kathak seekhna hai", "yoga me switch karna hai", "ab yoga join karna hai"). Only asking about a course ("yoga bhi sikhate ho?", "yoga ki fees?") is "QUESTION".
    - "TIMING_SELECTION": Customer is selecting or stating their preferred batch timing (e.g. "morning 7 am", "shaam 6 baje", "7:00-8:00 AM", "subah ka batch").
    - "TEACHER_SELECTION": Customer is selecting or stating their preferred instructor/teacher (e.g. "madhuri mam", "i want sneha mam", "vibha mittal", "aditi vyas").
    - "DAY_SELECTION": Customer is selecting or stating their preferred batch days (e.g. "tuesday thursday", "weekend batch", "sat sun", "tue/thu", "sat & sun").
    - "PACKAGE_SELECTION": Customer is selecting or stating their preferred package duration (e.g. "3 months", "1 month", "1 year", "3 mahine", "m3", "3m", "m1", "6m", "1y", "3", "1").
      • CRITICAL ADJACENCY RULE: If the AI in the recent transcript asked the customer to choose a package duration (e.g. "Which package duration would you like to choose?", "Aap inme se kaunsa package choose karna chahenge?"), and the customer responds with ANY duration, package shorthand ("m3", "3m", "m1", "6m", "1y", "3 months", "1 month", "1 year"), or package number, this is 100% "PACKAGE_SELECTION"! Set "selected_package" to that package duration! NEVER classify this as "QUESTION"!
    - "APP_LINK_REQUEST": Customer asks to receive or resend the app download link or website link, OR chooses/taps an app store platform button (e.g. "android app", "ios app", "app link", "download link", "play store", "app store", "send link", "link bhejo", "link do", "konsi app", "which app").
    - "COUPON_REQUEST": Customer asks for their coupon code or discount code.
    - "PROFILE_COMPLETED": Customer confirms they completed profile / app setup.
    - "AGENT_REQUEST": Customer explicitly wants human chat agent takeover ("agent", "human", "transfer to agent"). NEVER assign for phone call queries (use "PHONE_CALL_REQUEST"). NEVER assign for general guidance or button taps like "Yes, help me" (use "QUESTION" or "OTHER").
    - "PHONE_CALL_REQUEST": Customer explicitly wants to connect on a phone call, speak over the phone, or asks for phone numbers to call ("call me", "phone pe baat karni hai", "phone number do", "call par baat ho sakti hai", "give number", "want to talk on phone").
    - "DISINTEREST": Customer declines, rejects, or specifies their refusal obstacle/reason. This includes:
      • Explicit rejections: "not interested", "nahi chahiye", "cancel", "no", "nahi lena", "koi b nhi".
      • OBJECTION ANSWERS TO AI INQUIRIES: When the AI asked what is holding them back or why they are hesitating, and the customer names their obstacle (e.g. "timings", "timing", "fees", "price", "paise", "schedule"), this MUST be classified as "DISINTEREST" with is_disinterested = true!
    - "GREETING": Pure greeting without substantive question ("hi", "hello", "good morning").
    - "COMPLAINT": Refund dispute or legal grievance.
    - "PAYMENT_REQUEST": Customer wants to pay online, asks how to pay, asks for UPI QR code, payment scanner, or payment link (e.g. "pay online", "payment qr", "send qr", "scanner bhejo", "payment link", "how to pay", "kahan pay karein", "upi id bhejo").
    - "PAYMENT_CLAIM": Customer states they completed payment, sent a payment screenshot/slip, or asks to verify payment / confirm enrollment ("paid", "payment done", "maine pay kar diya", "screenshot check karo", "paise bhej diye", "fees bhar di", "enrollment confirm karo").
    - "CLASSES_NOT_SHOWING": Customer states that their enrolled/purchased class, batch, or course is not visible in the app, classes not showing, cannot access class, blank app screen, or asks why course is not showing after login/payment ("show nhi hori", "classes nahi dikh rahi", "batch not showing", "not able to access classes", "kaha se join kare", "cannot see my class", "krlia lkn show nahi hori").
    - "OTHER": Casual acknowledgement ("ok", "ok thk h", "thik h", "theek hai", "haan", "yes", "sure", "done", "sahi hai", "hnji", "proceed") or uncategorized.
      • CRITICAL: Casual agreement words without clock numbers MUST be classified as "OTHER", NEVER as "TIMING_SELECTION"! Casual agreement does NOT change, select, or state a timing!

13. "question_summary":
    - Brief 3-8 word English description of what they are asking about if customer_intent is "QUESTION", else null.

14. "detected_language":
    - Detect the customer's exact language and writing script from any language in the world (e.g. "English", "Hinglish (Latin script)", "Hindi (Devanagari script)", "Tamil (Latin script)", "Tamil (Tamil script)", "Spanish", "French", "German", "Arabic", etc.).
    - STRICT SCRIPT RULES — READ CAREFULLY:
      • LATIN/ROMAN ALPHABET = NEVER DEVANAGARI: If the customer's message contains ONLY standard ASCII/Latin characters (a-z, A-Z, 0-9, punctuation, spaces), it is physically impossible for it to be Devanagari script. You MUST classify it as "Hinglish (Latin script)" (if Indic/Hindi meaning) or "English" (if pure English).
      • Hinglish (Latin script): Any message typed in the Latin alphabet that uses Hindi/Urdu words, shortened forms, or phonetic transliterations. Examples: "fees kya h", "teachers kon h", "trial kon leta h", "mjhe tumpe trust nhi hora", "kya timing h", "nhi kathak ki fees bta", "seekhna h", "acha", "fees bta do", "kya h", "kon h", "kab h", "batao", "nahi lena", "thik h", "hnji", "kaise hoga", "mujhe chahiye". ALL of these MUST be classified as "Hinglish (Latin script)".
      • English: Message is in standard English words with no Hindi/Urdu terms.
      • English-compatible words NEVER decide the language: "ok", "okay", "yes", "sir", "mam", "madam", "plz", "pls", "thanks", "hi", "hello" are used by English speakers too. A sentence whose grammar and content words are English is "English" even if it contains them (e.g. "want to take demo first", "ok sir send the details", "plz share fees"). Decide from the WHOLE message, never from one word.
      • Classify as "Hindi (Devanagari script)" ONLY IF the customer's message literally contains Devanagari Unicode characters (e.g. "कथक की फीस बताओ", "नमस्ते", "क्या टाइमिंग है"). If you do NOT see actual Devanagari characters (अ आ इ ई etc.) in the message, NEVER output "Hindi (Devanagari script)"!
      • For any other language worldwide, accurately indicate the language and script (e.g. "Tamil (Latin script)", "Tamil (Tamil script)", "Spanish", "Arabic", etc.).

15. "explicit_language_request":
    - string or null: If customer explicitly asks to change language or talk in a specific language (e.g. "talk in Hindi", "speak in English", "Hindi please", "English me bolo", "switch language to Hindi"), specify the target language name (e.g. "Hindi", "English", "Hinglish"). Otherwise null.

16. "wants_resend_video":
    - boolean: true if customer explicitly asks to send or resend a tutorial video or guide (e.g. "video bhejo", "video nahi aayi", "send video again", "video dobara bhejo", "tutorial video", "resend video", "app video"). Otherwise false.
    - CRITICAL NEGATIVE GUARD: Set to FALSE if customer is asking for an INSTRUCTOR DEMO VIDEO, sample class, or teacher preview (e.g. "demo video", "demo", "sample video", "teacher demo", "nidhi demo", "video dikhao", "demo dikhao")! Teacher demo requests are informational queries ("QUESTION"), NOT tutorial video requests!

17. "claims_payment_or_enrollment":
    - boolean: true if customer states they already paid, completed payment, transferred money, sent a payment screenshot/slip, or asks to verify payment / confirm enrollment / confirm admission ("paid", "payment done", "maine payment kar di", "screenshot check karo", "paise bhej diye", "fees bhar di", "enrollment confirm karo", "is my payment received?"). Otherwise false.
    - CRITICAL NEGATIVE GUARD: Set to FALSE if customer is asking HOW to pay, wanting to pay online, or requesting a payment link/QR code (e.g. "pay online", "send qr", "how to pay")! Those are PAYMENT_REQUEST, NOT claims of having completed payment!

18. "wants_app_guide":
    - boolean: true if customer asks for or wants the app guide, app download video, profile setup video, or installation video/tutorial (e.g. "app guide", "app video", "how to download app video", "app video guide", "download video", "how to install app", "app kaise download kare video", "send app guide", "profile video"). Otherwise false.

19. "wants_trial_guide":
    - boolean: true if customer asks for or wants the trial booking video guide or how to book a trial class video/tutorial (e.g. "trial video guide", "trial video", "trial booking video", "how to book trial video", "demo booking video", "trial guide", "trial class video guide"). Otherwise false.

20. "unoffered_type":
    Must be ONE of "TIMING", "PACKAGE", "TEACHER", "COURSE", or null.
    Set when the customer asks for, selects, or mentions an entity NOT available in our course catalog or not offered for the active course:
    - "PACKAGE": Customer mentions an unoffered duration/package (e.g. "2 years", "2 yearly", "5 years", "2 months", "15 days", "6 weeks").
    - "TIMING": Customer mentions an unoffered class hour/batch (e.g. "3", "3pm", "3:00", "11-12", "9pm", "2 to 3").
    - "TEACHER": Customer mentions an instructor not conducting this course (e.g. "Deepanshu", "Rahul").
    - "COURSE": Customer asks for an unoffered course type NOT available in our Allowed Catalog Courses (e.g. "prenatal yoga", "swimming", "karate").
      CRITICAL: If the customer mentions any course or dance style that is in Allowed Catalog Courses (e.g. "ladies dance", "kathak", "western dance", "zumba", "music"), this is an OFFERED catalog course! Set selected_course to that course, and set unoffered_type to null! NEVER set unoffered_type to "COURSE" for an offered catalog course!
    - null: If the requested entity is valid/allowed or none was mentioned.

21. "unoffered_value":
    - string or null: The exact unoffered entity value mentioned by the customer (e.g. "2 Years", "3:00 PM", "Deepanshu", "Prenatal Yoga").

22. "unoffered_timing_mentioned":
    - string or null: If customer requested or mentioned an unoffered timing (e.g. "11-12", "3 pm", "3:00"), extract that timing string here. Otherwise null.

21. "cannot_access_classes":
    - boolean: true if customer states that their course/batch/class is not showing or not visible in the app, or they are unable to see or access their enrolled classes after login or payment ("show nhi hori", "krlia lkn classes show nhi hori", "classes nahi dikh rahi", "batch not showing", "not able to access classes", "kaha se join kare", "cannot see my class"). Otherwise false.

23. "preferred_start_date":
    - string or null: If the customer mentions or requests a future date, day, week, or month to join or start classes (e.g. "next month", "1st Dec", "from 15th", "next week", "agle mahine", "agle hafte", "kal se", "next monday", "after 10 days", "from 1st december"). Extract the exact stated future start time/date string (e.g. "1st Dec", "next month", "next week"). Otherwise null.
    - CRITICAL SALES & DISINTEREST GUARD: A customer wanting to start on a future date has HIGH ENROLLMENT INTENT. This is NEVER disinterest! Do NOT set "is_disinterested" = true, and do NOT classify as "DISINTEREST".

22. "conversation_summary":
    - string or null: A concise 1-2 sentence factual English summary of the customer's conversational journey so far based on the chronological transcript. Note what was offered, what was selected, any rejections or objections (e.g. "Customer rejected the available 10 batch timings due to a timing conflict."), and what the customer's current stance is.

24. "numbers_not_timing":
   - boolean, default false. Set true ONLY when BOTH hold: (a) the message contains numerals or number-words in ANY language/script (e.g. "99", "₹99/-", "٩٩", "७ दिन", "300 or 600", "2 clases", "12 mahine", digits inside an email address or phone number, ages, dates, ids) and every one of them clearly means something OTHER than a class time: a price, fee, GST/tax, amount, number of days/weeks/months/classes, age, phone, email, date, or id; AND (b) the customer is NOT stating, choosing, asking about or changing a batch timing/time slot/time of day in this message.
   - Judge by MEANING in whatever language the customer writes, never by digits alone. If the customer states or asks about any class time (e.g. "6", "6 pm", "5-6", "subah 7 baje", "evening"), or you are unsure, set false.

25. "language_unclear":
   - boolean, default false. Set true when the message alone is too short or neutral to tell which language the customer prefers: a bare acknowledgement ("ok", "yes", "haan", "thanks", "ok sir"), only numbers / times / prices, a name, an email, a single word, an emoji or a button label. Set false whenever the message has enough real words to judge the language, and ALWAYS false when the customer explicitly asks to change language. When true, the customer keeps their previously detected language.

26. "wants_trust_proof":
   - boolean, default false. Set true when the customer, in ANY language or script, doubts or asks whether Sensationz is genuine / legit / real / a registered company, or asks for proof to verify us (GST number, company registration, reviews, ratings, social media, "how do I trust you", "is this fake?", "kya aap genuine ho?", "company registered hai?", "GST number do", "reviews dikhao"). Judge by MEANING, never by keywords.
   - Do NOT set it for ordinary course / fee / timing questions. An angry accusation, refund demand or legal threat is "is_complaint_or_refund" instead; if the customer both doubts us AND is angry or threatening, set is_complaint_or_refund true as well.

27. "wants_schedule_change":
   - boolean, default false. Set true when the customer, in ANY language or script, wants, insists on or argues for a class time, teacher, days or start date DIFFERENT from the batch they already have, or says their current batch does not suit them, INCLUDING short follow-ups that only make sense from the transcript ("you said yes", "you told me that time", "it is not working for me"). Judge by MEANING of the LATEST message using the transcript, never by keywords.
   - false for questions about their own existing class (when is my class, how to join), for plain acknowledgements ("ok", "thanks"), and for simply attending or starting their existing batch (e.g. "from today").

28. "time_is_reference_only":
   - boolean, default false. Set true when the LATEST message mentions a class time ONLY to point at the teacher, class or video it is asking about (e.g. "what is the experience of the madam who takes the 7 pm class", "send the video of the 6 am teacher", "7 baje wali class ki fees?"), in ANY language or script. false whenever the customer chooses, wants, asks to join or asks to change to that time, answers which time suits them, or you are unsure. Judge by MEANING.

29. "spam_signal":
   - string, one of "none" | "spam" | "ignore", default "none". Judge by MEANING in ANY language or script (including Hindi, Hinglish, and regional languages); never treat a genuine enquiry as spam/ignore just because it is in a regional Indian language or fancy Unicode font.
   - "none": anything about joining classes, fees, timings, payments, stop/opt-out, HR/teaching jobs, complaints/refunds (even angry/rude accusations demanding a refund), existing-student/event questions, short replies/answers to a prior bot question ("ok", "yes", "hi", "7", "3"), `[MEDIA:...]` payment-app receipts (Paytm/PhonePe/BHIM/super.money/Canara/GPay auto-appended promo captions), or WhatsApp `catalog_id` order payloads.
   - "spam" (in ANY language, incl. Hinglish): unwanted promo/AI-video/content-creator/editing/marketing/B2B/collab/commission-to-promote pitches (a student asking for a referral/group discount to join with friends is "none"), follow/like/subscribe requests, unrelated links or broadcast forwards, crypto/lottery/betting/loan scams, or flirting/sexual/vulgar requests (e.g. "xxx", explicit slurs or sexual favors without a refund complaint).
   - "ignore" (in ANY language, incl. Hindi/Hinglish): meaningless keyboard gibberish (incl. 1-2 random letters with no answer context, e.g. "xk", "z"), foreign-language text unrelated to our classes (e.g. unrelated news/sentences), pure compliments/appreciation with no question (e.g. "very nice video", "laajawab performance"), or wrong-recipient / accidental messages (e.g. "wrong number", "bhai packet gate pe rakh dena", unrelated order/delivery messages). When genuinely unsure whether it could be a class enquiry, use "none".

30. "wants_other_price":
   - boolean, default false. Judge by MEANING of the LATEST message, in ANY language or script. Set true when it:
     • says or implies that our price is lower somewhere else (our app, website, an ad, Instagram, a friend or student who paid less, an earlier price) or that we are asking for more than that, also when annoyed or angry about it ("ye to cheating hai"), offers a screenshot of that price, or asks whether a price they saw there is right ("app me 500 likha hai, sahi hai?"); or
     • asks for a lower / special / last price; or
     • asks for or about any discount or offer beyond our prices once those prices are in the transcript (friends or family joining together, student, longer package, "extra offer mil sakta hai?").
   - Set false for: asking our fees, offer price, GST or extra charges; asking whether there is any offer or discount while our prices are NOT in the transcript yet; answering OUR OWN message that offered them extra discounts or a special offer ("Would you like extra discounts?" -> "haan chahiye", "kitna milega?"), or asking how long our offer lasts; comparing two of our own courses ("dance 600 ka hai to kathak 1500 ka kyu?"); our own per-day price ("aapne 6 rupay roz bola tha"); only saying it is expensive; another academy's price; the trial / 1 Week Pass price; asking for a coupon code; classes not showing in the app; a refund demand.
   - When true, is_complaint_or_refund stays false even if they are angry or call us cheats (true only if they ask for their money back). This rule changes no other field.

31. "other_price_amount":
   - number or null. Only with wants_other_price: the price in rupees they say they saw, someone else paid, or they want to pay (e.g. "app me 700 hai, 826 kyu maang rahe ho" -> 700). null when they name no such price, or name only the price WE are asking for ("tum 700 maang rahe ho, app me kam hai" -> null).

32. Asking for our customer support / support team itself ("customer support chahiye", "connect me to support") is requests_human_agent true and customer_intent "AGENT_REQUEST". Only mentioning support, or asking for its phone number, is not ("ok, I will call support", "the support number is not working", "support number fir se bhejo").

RESPOND ONLY WITH STRICT JSON matching this schema:
{
  "app_installed_stated": "confirmed" | "denied" | "unmentioned",
  "profile_created_stated": "confirmed" | "denied" | "unmentioned",
  "selected_timing": string | null,
  "requested_start_24h": string | null,
  "requested_end_24h": string | null,
  "requested_timing_period": string | null,
  "timing_period": string | null,
  "numbers_not_timing": boolean,
  "time_is_reference_only": boolean,
  "language_unclear": boolean,
  "wants_trust_proof": boolean,
  "wants_schedule_change": boolean,
  "wants_other_price": boolean,
  "other_price_amount": number | null,
  "selected_teacher": string | null,
  "selected_days": string | null,
  "selected_package": string | null,
  "selected_course": string | null,
  "wants_trial": boolean,
  "wants_demo_video": boolean,
  "wants_app_link": boolean,
  "requests_qr": boolean,
  "requests_human_agent": boolean,
  "wants_phone_call": boolean,
  "wants_hr": boolean,
  "spam_signal": "none" | "spam" | "ignore",
  "is_coupon_requested": boolean,
  "is_disinterested": boolean,
  "is_complaint_or_refund": boolean,
  "customer_intent": string,
  "question_summary": string | null,
  "detected_language": string,
  "explicit_language_request": string | null,
  "wants_resend_video": boolean,
  "claims_payment_or_enrollment": boolean,
  "cannot_access_classes": boolean,
  "preferred_start_date": string | null,
  "wants_stop_messaging": boolean,
  "timing_ambiguous": boolean,
  "wants_app_guide": boolean,
  "wants_trial_guide": boolean,
  "unoffered_type": "TIMING" | "PACKAGE" | "TEACHER" | "COURSE" | null,
  "unoffered_value": string | null,
  "unoffered_timing_mentioned": string | null,
  "conversation_summary": string | null
}"""


EXTRACTOR_SYSTEM_PROMPT_COMPACT = """You are a silent semantic state extractor for a WhatsApp course counsellor.
Analyze the latest customer message together with the supplied session context and transcript.
Return ONLY one valid JSON object. Never write a customer-facing reply. Never invent catalog values.

Rules:
- Use the exact canonical course, timing, teacher, day, and package values supplied in context.
- A broad period such as morning/evening is not an exact timing. Keep selected_timing null and set requested_timing_period.
- numbers_not_timing is true ONLY if every number in the message (in any language/script) is clearly a price, GST, amount, count of days/weeks/months/classes, age, phone, email, date or id AND the customer is not stating or asking about a class time; if unsure, false.
- A bare hour is ambiguous when both AM and PM exist. Keep selected_timing null and set timing_ambiguous.
- An unavailable timing, teacher, package, or course stays null and sets unoffered_type and unoffered_value.
- Informational questions are not selections. Casual acknowledgements are OTHER.
- A future start date is purchase intent, not disinterest.
- STOP_MESSAGING, COMPLAINT, AGENT_REQUEST, PHONE_CALL_REQUEST, PAYMENT_CLAIM, and PAYMENT_REQUEST must be distinguished carefully.
- AGENT_REQUEST / requests_human_agent: they ask for a person, an agent or our customer support ("customer support chahiye", "connect me to support"). Only mentioning support ("ok, I will call support", "the support number is not working"), asking for its phone number, or a general "help me" is not a request.
- PAYMENT_REQUEST means asking how to pay or asking for QR/link. PAYMENT_CLAIM means saying payment was already completed.
- When "Payment QR Already Sent" is yes, requests_qr / PAYMENT_REQUEST is true ONLY if the latest message itself asks for the QR/link/UPI details again, says it was not received or cannot be scanned, or asks how to pay. Acknowledgements ("ok", "yes", "will pay soon"), thanks and other questions are false, whatever the bot's previous message said.
- Demo-video requests are not tutorial-video requests. App and trial guide requests are separate from teacher demos.
- Detect the language and script actually used. ASCII Hindi/Hinglish is Latin-script Hinglish; do not call it Devanagari.
- time_is_reference_only is true when the LATEST message mentions a class time only to point at the teacher, class or video it asks about ("experience of the madam who takes the 7 pm class"); false when the customer chooses or wants that time, or if unsure.
- wants_trust_proof is true when the customer doubts whether Sensationz is genuine/registered or asks for proof (GST number, registration, reviews, ratings, social media). A calm doubt is NOT is_complaint_or_refund; anger, refund demands and threats are.
- wants_hr is true ONLY when the latest message is the person wanting to WORK for Sensationz or needing our HR (job, vacancy, internship, CV, wanting to teach or train here, e.g. "main sikhana chahti hun", "do you hire teachers?", "teaching opportunities?", salary/resignation/experience letter, asking for the HR contact). Wanting to LEARN is never HR. Only saying what they do or know (their job, workplace or profession, having no job, when they are free, "I am an instructor myself") is false, as are questions about our teachers, teacher-training or job-oriented courses, placement, a government-job or salary question about what a course leads to, "how much pay" about our fees, and a job/interview named only as the reason for learning or as why they are busy. If unsure, false.
- wants_schedule_change is true when the LATEST message wants or insists on a class time / teacher / days / start date different from the batch they already have, or says it does not suit them, including transcript-dependent follow-ups ("you said yes", "you told me that time"); false for questions about their own class, plain acknowledgements, and simply attending or starting their existing batch ("from today").
- wants_other_price (judge the LATEST message by meaning, in any language) is true when it says or implies our price is lower somewhere else (our app, website, an ad, Instagram, a friend or student who paid less, an earlier price) or that we ask for more than that, also when annoyed or angry about it, offers a screenshot of that price, or asks whether a price they saw there is right ("app me 500 likha hai, sahi hai?"); when it asks for a lower / special / last price; or when it asks for or about any discount or offer beyond our prices once those prices are in the transcript (friends or family joining together, student, longer package). It is false when they answer OUR OWN message that offered them extra discounts or a special offer ("Would you like extra discounts?" -> "haan chahiye", "kitna milega?"), and false for asking our fees, offer price, GST or extra charges; asking whether there is any offer or discount while our prices are NOT in the transcript yet; asking how long our offer lasts; comparing two of our own courses ("dance 600 ka hai to kathak 1500 ka kyu?"); our own per-day price ("aapne 6 rupay roz bola tha"); only saying it is expensive; another academy's price; the trial / 1 Week Pass price; asking for a coupon code; classes not showing in the app; a refund demand. When true, is_complaint_or_refund stays false even if they are angry or call us cheats (true only if they ask for their money back). This rule changes no other field.
- other_price_amount: only with wants_other_price, the price in rupees they saw, someone else paid, or they want to pay ("app me 700 hai, 826 kyu maang rahe ho" -> 700); null when they name none, or only the price WE ask for ("tum 700 maang rahe ho, app me kam hai" -> null).
- Words like ok, yes, sir, mam, plz, pls, thanks do not make a message Hinglish; judge the whole message. language_unclear is true for acknowledgements, numbers/times, names, emails, single words, emojis (keep the earlier language); false when there are enough real words or an explicit language request.
- Set question_summary only for QUESTION. Set conversation_summary to a short factual summary or null.
- spam_signal: "none" | "spam" | "ignore" (default "none"). Judge by MEANING in ANY language/script (never flag a genuine enquiry just because it is in an Indian regional language or fancy Unicode font). "none" for anything about classes, fees, timings, payments, stop/opt-out, HR/teaching jobs, complaints/refunds (even angry refund accusations), existing-student/event questions, short replies/answers to a prior bot question ("ok", "yes", "hi", "7", "3"), `[MEDIA:...]` payment-app receipts (Paytm/PhonePe/BHIM/super.money/Canara/GPay promo captions), or WhatsApp `catalog_id` order payloads. "spam" (any language, incl. Hinglish) for unwanted promo/AI-video/editing/marketing/B2B/collab/commission-to-promote pitches (a student asking for a referral/group discount to join with friends is "none"), follow/like/subscribe requests, unrelated links or broadcast forwards, crypto/lottery/betting/loan scams, or flirting/sexual/vulgar requests ("xxx", sexual favors/slurs without a refund complaint). "ignore" (any language, incl. Hindi/Hinglish) for meaningless keyboard gibberish (incl. 1-2 random letters with no answer context like "xk", "z"), unrelated foreign-language text, pure compliments with no question ("very nice video", "laajawab performance"), or wrong-recipient/accidental messages ("wrong number", "bhai packet gate pe rakh dena", unrelated order/delivery messages). When genuinely unsure if it could be an enquiry, use "none".

Return exactly this schema, using null for unknown strings and false for unknown booleans:
{
  "app_installed_stated": "confirmed" | "denied" | "unmentioned",
  "profile_created_stated": "confirmed" | "denied" | "unmentioned",
  "selected_timing": string | null,
  "requested_start_24h": string | null,
  "requested_end_24h": string | null,
  "requested_timing_period": string | null,
  "timing_period": string | null,
  "numbers_not_timing": boolean,
  "time_is_reference_only": boolean,
  "language_unclear": boolean,
  "wants_trust_proof": boolean,
  "wants_schedule_change": boolean,
  "wants_other_price": boolean,
  "other_price_amount": number | null,
  "selected_teacher": string | null,
  "selected_days": string | null,
  "selected_package": string | null,
  "selected_course": string | null,
  "wants_trial": boolean,
  "wants_demo_video": boolean,
  "wants_app_link": boolean,
  "requests_qr": boolean,
  "requests_human_agent": boolean,
  "wants_phone_call": boolean,
  "wants_hr": boolean,
  "spam_signal": "none" | "spam" | "ignore",
  "is_coupon_requested": boolean,
  "is_disinterested": boolean,
  "is_complaint_or_refund": boolean,
  "is_out_of_scope": boolean,
  "customer_intent": string,
  "question_summary": string | null,
  "detected_language": string,
  "explicit_language_request": string | null,
  "wants_resend_video": boolean,
  "claims_payment_or_enrollment": boolean,
  "cannot_access_classes": boolean,
  "preferred_start_date": string | null,
  "wants_stop_messaging": boolean,
  "timing_ambiguous": boolean,
  "wants_app_guide": boolean,
  "wants_trial_guide": boolean,
  "unoffered_type": "TIMING" | "PACKAGE" | "TEACHER" | "COURSE" | null,
  "unoffered_value": string | null,
  "unoffered_timing_mentioned": string | null,
  "conversation_summary": string | null
}"""


async def extract_intent_and_state_changes(
    text: str,
    state: Optional[Dict[str, Any]] = None,
    history: Optional[list] = None,
) -> Dict[str, Any]:
    """
    Executes the silent Extractor call.
    Returns structured dictionary with semantic state changes and intent.
    Falls back to _empty_flags() on any failure.
    """
    if not text or not text.strip():
        return _empty_flags()

    s = state or {}

    # Build chronological interleaved transcript from recent conversation history (last 8 turns)
    transcript_turns = []
    if history:
        for turn in history[-8:]:
            role = "Customer" if turn.get("role") in ("user", "customer") else "AI"
            content = (turn.get("content") or "").strip()
            if content:
                clean_content = content[:400] + ("..." if len(content) > 400 else "")
                transcript_turns.append(f"[{role}]: \"{clean_content}\"")
    
    interleaved_transcript = "\n".join(transcript_turns) if transcript_turns else "None (New conversation)"

    from src.core import kb_loader
    from src.core.helpers import (
        get_available_timings,
        get_course_instructors,
        resolve_canonical_teacher,
        get_available_days_for_batch,
        normalize_day_string,
        get_day_code,
    )
    active_cid = s.get("course") or kb_loader.detect_course_from_text(text, default_course=None) or ""
    course_pkgs = list(kb_loader.get_valid_packages(active_cid).keys()) if active_cid else ["1 Month", "3 Months", "6 Months", "1 Year"]
    pkgs_str = ", ".join(f'"{p}"' for p in course_pkgs) if course_pkgs else '"1 Month", "3 Months", "6 Months", "1 Year"'

    # Canonical teachers for active course (or all catalog courses if course not yet known)
    course_teachers = get_course_instructors(active_cid if active_cid else None)
    teachers_str = ", ".join(f'"{t}"' for t in course_teachers) if course_teachers else '"Check Course Batches"'

    # Canonical timings for active course (includes all course batches so customer requests are properly recognized)
    course_batches = [b.get("time_12h", "").strip() for b in get_available_timings(active_cid)] if active_cid else []
    timings_str = ", ".join(f'"{t}"' for t in course_batches if t) if course_batches else '"Check Course Batches"'

    # Canonical days for active course
    course_days = get_available_days_for_batch(active_cid if active_cid else None)
    days_str = ", ".join(f'"{d}"' for d in course_days) if course_days else '"Check Course Batches"'

    catalog_courses = [item.get("name") for item in kb_loader.get_course_catalog() if item.get("name")]
    catalog_str = ", ".join(f'"{c}"' for c in catalog_courses)

    amb_hr_ctx = s.get("ambiguous_hour") or ""
    context_prompt = (
        f"CUSTOMER SESSION CONTEXT:\n"
        f"- Current Stage: {s.get('stage', 'NEW')}\n"
        f"- Refusal / Objection Stage: {s.get('refusal_stage', 0)}\n"
        f"- Active Course: {s.get('course') or 'None (Not Selected)'}\n"
        f"- Pending Ambiguous Timing Hour: {f'{amb_hr_ctx} (Awaiting Morning vs Evening preference)' if amb_hr_ctx else 'None'}\n"
        f"- Allowed Catalog Courses: [{catalog_str}]\n"
        f"- Allowed Canonical Batch Timings for Active Course: [{timings_str}]\n"
        f"- Allowed Canonical Batch Days for Active Course: [{days_str}]\n"
        f"- Allowed Canonical Packages for Active Course: [{pkgs_str}]\n"
        f"- Allowed Canonical Instructors for Active Course: [{teachers_str}]\n"
        f"- Selected Package: {s.get('package') or s.get('selected_duration') or 'None'}\n"
        f"- Selected Timing: {s.get('timing') or s.get('selected_timing') or 'None'}\n"
        f"- Selected Teacher: {s.get('selected_teacher') or 'None'}\n"
        f"- Selected Days: {s.get('days') or s.get('selected_days') or 'None'}\n"
        f"- App Installed in State: {bool(s.get('app_installed'))}\n"
        f"- Profile Created in State: {bool(s.get('profile_created'))}\n"
        f"- Welcome Coupon Already Sent: {bool(s.get('coupon_sent'))}\n"
        f"- Payment QR Already Sent: {'yes' if (s.get('qr_code_sent') or s.get('is_qr_sent') or str(s.get('last_qr_id') or s.get('qr_id') or '').startswith('qr_')) else 'no'}\n\n"
        f"RECENT CONVERSATION (Chronological Order):\n"
        f"{interleaved_transcript}\n\n"
        f"LATEST CUSTOMER MESSAGE:\n\"{text.strip()}\""
    )

    try:
        llm = _get_classifier_llm()
        compact_prompt_enabled = os.getenv("PROMPT_OPTIMIZATION_V2", "false").lower() in {
            "1", "true", "yes", "on"
        }
        extractor_prompt = (
            EXTRACTOR_SYSTEM_PROMPT_COMPACT
            if compact_prompt_enabled
            else EXTRACTOR_SYSTEM_PROMPT
        )
        response = await llm.ainvoke([
            SystemMessage(content=extractor_prompt),
            HumanMessage(content=context_prompt),
        ])
        raw = response.content.strip().strip("`").replace("json\n", "").strip()
        data = json.loads(raw)

        # Normalize and validate outputs against fallback defaults
        clean = _empty_flags()
        for k in clean:
            if k in data:
                clean[k] = data[k]

        # Ensure strict typing on boolean flags
        for bool_key in [
            "wants_trial", "wants_demo_video", "wants_app_link", "requests_qr",
            "requests_human_agent", "wants_phone_call", "is_coupon_requested", "is_disinterested",
            "is_complaint_or_refund", "is_out_of_scope", "wants_hr", "wants_stop_messaging", "wants_resend_video", "claims_payment_or_enrollment",
            "cannot_access_classes", "wants_demo", "wants_app_guide", "wants_app_video_guide",
            "wants_trial_guide", "wants_trial_video_guide", "numbers_not_timing", "time_is_reference_only", "language_unclear", "wants_trust_proof", "wants_schedule_change", "wants_other_price",
        ]:
            val = clean.get(bool_key)
            if isinstance(val, str):
                clean[bool_key] = val.lower() in ("true", "1", "yes")
            else:
                clean[bool_key] = bool(val)

        if clean["wants_hr"]:  # the HR number goes out only when a second, differently-scoped check agrees: a real enquiry is never sent to HR on one model's say-so
            clean["wants_hr"] = (await classify_dm_async(text, history))[0] == "hr"

        spam_val = str(clean.get("spam_signal") or "none").strip().lower()
        clean["spam_signal"] = spam_val if spam_val in ("none", "spam", "ignore") else "none"

        clean["wants_app_guide"] = bool(clean.get("wants_app_guide") or data.get("wants_app_video_guide"))
        clean["wants_app_video_guide"] = clean["wants_app_guide"]
        clean["wants_trial_guide"] = bool(clean.get("wants_trial_guide") or data.get("wants_trial_video_guide"))
        clean["wants_trial_video_guide"] = clean["wants_trial_guide"]

        clean["wants_one_on_one"] = is_one_on_one_request(text)  # the only signal; never the model's guess

        # Sync semantic request flags with customer_intent without raw-text regex overrides
        if clean.get("customer_intent") == "STOP_MESSAGING" or clean.get("wants_stop_messaging"):
            clean["wants_stop_messaging"] = True
            clean["customer_intent"] = "STOP_MESSAGING"
            clean["is_disinterested"] = True

        if clean.get("customer_intent") == "OUT_OF_SCOPE":
            clean["is_out_of_scope"] = True
        elif clean.get("is_out_of_scope") and clean.get("customer_intent") not in ("DISINTEREST", "COMPLAINT", "AGENT_REQUEST", "PHONE_CALL_REQUEST"):
            clean["customer_intent"] = "OUT_OF_SCOPE"

        if clean.get("customer_intent") == "PHONE_CALL_REQUEST":
            clean["wants_phone_call"] = True
        elif clean.get("wants_phone_call") and clean.get("customer_intent") not in ("DISINTEREST", "COMPLAINT", "AGENT_REQUEST"):
            clean["customer_intent"] = "PHONE_CALL_REQUEST"

        if clean.get("wants_phone_call"):
            clean["requests_human_agent"] = False

        if clean.get("customer_intent") == "PAYMENT_REQUEST":
            clean["requests_qr"] = True
        elif clean.get("requests_qr") and clean.get("customer_intent") not in ("DISINTEREST", "COMPLAINT", "AGENT_REQUEST", "PHONE_CALL_REQUEST"):
            clean["customer_intent"] = "PAYMENT_REQUEST"

        if clean.get("customer_intent") == "APP_LINK_REQUEST":
            clean["wants_app_link"] = True
        elif clean.get("wants_app_link") and clean.get("customer_intent") not in ("DISINTEREST", "COMPLAINT", "AGENT_REQUEST", "PHONE_CALL_REQUEST"):
            clean["customer_intent"] = "APP_LINK_REQUEST"

        # Class preview and instructor demo inquiries must never trigger tutorial guides or trial requests (Rule A)
        text_lower = text.lower()
        is_missed_class_inquiry = any(w in text_lower for w in ["missed", "miss ho", "chhoot", "backup"])
        demo_kws = [
            "demo class", "demo chahiye", "sample video", "sample class", "give demo", "pls give demo",
            "give me demo", "ek demo", "1 demo", "demo", "sample", "preview", "teaching style",
            "want to see", "i want to see", "dekhna", "dikhao", "kaisa hota hai", "kaisa sikhate", "dance class video"
        ]
        is_preview_inquiry = bool(
            clean.get("wants_demo_video")
            or any(w in text_lower for w in demo_kws)
            or (any(w in text_lower for w in ["video", "videos", "class recording"]) and not is_missed_class_inquiry)
        )
        # The model judged by MEANING that the customer wants to ATTEND a class first (e.g. "I want a demo class first"):
        # that is the 1 Week Pass offer, not a video preview. Keyword matching must not override that judgement.
        llm_wants_pass = bool(clean.get("wants_trial")) and not clean.get("wants_demo_video")
        if llm_wants_pass:
            is_preview_inquiry = False
        if is_preview_inquiry:
            clean["wants_demo"] = True
            clean["wants_demo_video"] = True
            is_resend_kw = any(w in text_lower for w in ["again", "resend", "dobara", "phir se", "fir se", "nahi aayi", "nahi aaya", "not received", "didn't get"])
            clean["wants_resend_video"] = bool(clean.get("wants_resend_video") or is_resend_kw)
            clean["wants_app_guide"] = False
            clean["wants_app_video_guide"] = False
            clean["wants_trial_guide"] = False
            clean["wants_trial_video_guide"] = False
            # (wants_trial is left exactly as the model judged it: false for a pure watch request, true when it is ambiguous)

        # Validate selected timing against allowed canonical course batches (supports button text e.g. "5:00 PM", and casual formats e.g. "12pm", "12-1")
        is_timing_settled = bool(
            is_payment_verified(s)
            or s.get("timing")
            or s.get("awaiting_email_fulfillment")
        )

        # Check if the user's actual raw text is a colloquial bare hour (e.g. '5bje', '5 baje', '5', '7bje')
        # without explicit meridiem (AM/PM/subah/shaam). This prevents the LLM classifier from prematurely
        # guessing a specific AM/PM slot and bypassing morning vs evening ambiguity check.
        u_raw = text.strip().lower()
        u_clean = u_raw.replace(" ", "").replace("-", "to")
        u_has_am = any(w in u_raw for w in ["am", "morning", "subah", "sawere", "savere", "mrng", "morng"])
        u_has_pm = any(w in u_raw for w in ["pm", "evening", "shaam", "sham", "night", "raat", "dopahar", "afternoon"])

        colloquial_text_match = (
            re.search(r"^(\d{1,2})(?::00)?(?:to\d{1,2}(?::00)?)?(?:bje|baje|o'?clock)?$", u_clean)
            or re.search(r"\b(\d{1,2})\s*(?:bje|baje|baze|o'?clock)\b", u_raw)
        )
        is_user_bare_hour = (
            not is_timing_settled
            and not (u_has_am or u_has_pm)
            and not clean.get("selected_package")
            and clean.get("customer_intent") not in ("DISINTEREST", "COMPLAINT", "AGENT_REQUEST", "PHONE_CALL_REQUEST", "PACKAGE_SELECTION")
            and bool(colloquial_text_match or (u_clean.isdigit() and 1 <= int(u_clean) <= 12))
        )

        matched_batch = None
        clean_user = ""
        raw_timing = None

        if is_user_bare_hour:
            target_hr = int(colloquial_text_match.group(1)) if colloquial_text_match else int(u_clean)
            clean_user = str(target_hr)
            candidates = []
            for b in course_batches:
                try:
                    start_hr = int(b.split(":")[0])
                    if start_hr == target_hr:
                        candidates.append(b)
                except Exception:
                    pass
            candidates = list(dict.fromkeys(candidates))
            has_am = any("am" in c.lower() for c in candidates)
            has_pm = any("pm" in c.lower() for c in candidates)

            if len(candidates) == 1 or (not (has_am and has_pm) and candidates):
                matched_batch = candidates[0]
            elif len(candidates) > 1 and has_am and has_pm:
                period_hint = (s.get("timing_period") or "").lower()
                if period_hint in ("evening", "afternoon", "pm"):
                    pm_cands = [c for c in candidates if "pm" in c.lower()]
                    if pm_cands:
                        matched_batch = pm_cands[0]
                elif period_hint in ("morning", "am"):
                    am_cands = [c for c in candidates if "am" in c.lower()]
                    if am_cands:
                        matched_batch = am_cands[0]

                if not matched_batch:
                    clean["timing_ambiguous"] = True
                    clean["ambiguous_hour"] = target_hr
                    clean["ambiguous_timing_candidates"] = candidates
                    clean["selected_timing"] = None
                    clean["unoffered_type"] = None
                    clean["unoffered_value"] = None
                    clean["unoffered_timing_mentioned"] = None
                    clean["customer_intent"] = "TIMING_SELECTION"
                    clean["question_summary"] = f"Clarify morning vs evening for {target_hr} o'clock"
        else:
            raw_timing = clean.get("selected_timing") or clean.get("unoffered_timing_mentioned")
            if not raw_timing and not clean.get("selected_package") and clean.get("customer_intent") not in ("DISINTEREST", "COMPLAINT", "AGENT_REQUEST", "PHONE_CALL_REQUEST", "PACKAGE_SELECTION"):
                if not is_timing_settled:
                    raw_timing = text.strip()

            if raw_timing and isinstance(raw_timing, str):
                r_low = raw_timing.strip().lower()
                clean_user = r_low.replace(" ", "").replace("-", "to")

                # Colloquial bare hour resolution (e.g. '7bje', '7 baje', '7', '6 baje', '5')
                colloquial_hr_match = re.search(r"^(\d{1,2})(?:bje|baje|o'?clock)?$", clean_user) or re.search(r"\b(\d{1,2})\s*(?:bje|baje|baze)\b", r_low)
                if colloquial_hr_match or clean_user.isdigit():
                    target_hr = int(colloquial_hr_match.group(1)) if colloquial_hr_match else int(clean_user)
                    candidates = []
                    for b in course_batches:
                        try:
                            start_hr = int(b.split(":")[0])
                            if start_hr == target_hr:
                                candidates.append(b)
                        except Exception:
                            pass
                    candidates = list(dict.fromkeys(candidates))
                    has_am = any("am" in c.lower() for c in candidates)
                    has_pm = any("pm" in c.lower() for c in candidates)

                    if len(candidates) == 1 or (not (has_am and has_pm) and candidates):
                        # Unambiguous single slot or all candidates belong to the same period (e.g. evening-only or morning-only course)
                        matched_batch = candidates[0]
                    elif len(candidates) > 1 and has_am and has_pm:
                        period_hint = (s.get("timing_period") or "").lower()
                        if not period_hint:
                            if any(w in text.lower() for w in ["evening", "sham", "shaam", "raat", "night", "pm", "afternoon", "dopahar"]):
                                period_hint = "evening"
                            elif any(w in text.lower() for w in ["morning", "subah", "am"]):
                                period_hint = "morning"
                        if period_hint in ("evening", "afternoon", "pm"):
                            pm_cands = [c for c in candidates if "pm" in c.lower()]
                            if pm_cands:
                                matched_batch = pm_cands[0]
                        elif period_hint in ("morning", "am"):
                            am_cands = [c for c in candidates if "am" in c.lower()]
                            if am_cands:
                                matched_batch = am_cands[0]
                        
                        if not matched_batch:
                            # Genuinely ambiguous hour across morning and evening (e.g. 7 AM vs 7 PM both exist in Yoga)
                            clean["timing_ambiguous"] = True
                            clean["ambiguous_hour"] = target_hr
                            clean["ambiguous_timing_candidates"] = candidates
                            clean["selected_timing"] = None
                            clean["unoffered_type"] = None
                            clean["unoffered_value"] = None
                            clean["unoffered_timing_mentioned"] = None
                            clean["customer_intent"] = "TIMING_SELECTION"
                            clean["question_summary"] = f"Clarify morning vs evening for {target_hr} o'clock"

                if not matched_batch and not clean.get("timing_ambiguous"):
                    clean_u_compact = clean_user.replace("–", "to").replace(":00", "")
                    for b in course_batches:
                        b_low = b.lower()
                        norm_b = b_low.replace("–", " to ").replace("-", " to ")
                        if r_low == b_low or r_low == norm_b:
                            matched_batch = b
                            break
                        # Match start hour/meridiem: e.g. '12pm' -> '12:00 PM', '5pm' -> '5:00 PM'
                        start_part = norm_b.split(" to ")[0].replace(":00", "").replace(" ", "")
                        if clean_u_compact == start_part or clean_user == start_part:
                            matched_batch = b
                            break
                        # Match full range: e.g. '12to1' or '12pmto1pm'
                        clean_batch = norm_b.replace(":00", "").replace(" ", "")
                        if clean_u_compact == clean_batch or clean_u_compact == clean_batch.replace("pm", "").replace("am", "") or clean_user == clean_batch:
                            matched_batch = b
                            break

        if matched_batch:
            clean["selected_timing"] = matched_batch
            clean["timing_ambiguous"] = False
            clean["ambiguous_hour"] = None
            clean["ambiguous_timing_candidates"] = None
            clean["timing_resolution_status"] = "SELECTED"
            clean["timing_selection_attempted"] = True
            clean["unoffered_timing_mentioned"] = None
            if clean.get("unoffered_type") == "TIMING":
                clean["unoffered_type"] = None
                clean["unoffered_value"] = None
            clean["is_disinterested"] = False
            if clean.get("customer_intent") in ("QUESTION", "COURSE_INQUIRY", "DISINTEREST", "OTHER", None):
                clean["customer_intent"] = "TIMING_SELECTION"
        else:
            clean["selected_timing"] = None

        # Period Detection: Trust LLM brain extraction first, fallback to basic keywords
        detected_period = clean.get("timing_period")
        if not detected_period:
            if re.search(r"\b(morning|subah|sbh|subha|sawere|savere|mrng|early morning)\b", text, re.IGNORECASE):
                detected_period = "Morning"
            elif re.search(r"\b(evening|shaam|sham|night|raat)\b", text, re.IGNORECASE):
                detected_period = "Evening"
            elif re.search(r"\b(afternoon|dopahar)\b", text, re.IGNORECASE):
                detected_period = "Afternoon"

        if detected_period:
            clean["timing_period"] = detected_period
            clean["is_disinterested"] = False
            if clean.get("customer_intent") in ("QUESTION", "COURSE_INQUIRY", "DISINTEREST", "OTHER", None):
                clean["customer_intent"] = "TIMING_SELECTION"

            # If previous state had an unresolved ambiguous timing, settle it with the detected period!
            amb_candidates = s.get("ambiguous_timing_candidates") or []
            if not amb_candidates and s.get("ambiguous_hour"):
                try:
                    t_hr = int(s["ambiguous_hour"])
                    for b in course_batches:
                        try:
                            if int(b.split(":")[0]) == t_hr:
                                amb_candidates.append(b)
                        except Exception:
                            pass
                    amb_candidates = list(dict.fromkeys(amb_candidates))
                except Exception:
                    pass

            if (s.get("timing_ambiguous") or s.get("ambiguous_hour")) and amb_candidates:
                period_low = (detected_period or "").lower()
                if period_low in ("morning", "am", "sbh", "subah", "sawere", "savere", "mrng"):
                    m_c = [c for c in amb_candidates if "am" in c.lower()]
                    if m_c:
                        clean["selected_timing"] = m_c[0]
                        clean["timing_ambiguous"] = False
                        clean["ambiguous_hour"] = None
                        clean["ambiguous_timing_candidates"] = None
                        clean["timing_resolution_status"] = "SELECTED"
                        clean["timing_selection_attempted"] = True
                elif period_low in ("evening", "afternoon", "pm", "shaam", "sham", "raat"):
                    m_c = [c for c in amb_candidates if "pm" in c.lower()]
                    if m_c:
                        clean["selected_timing"] = m_c[0]
                        clean["timing_ambiguous"] = False
                        clean["ambiguous_hour"] = None
                        clean["ambiguous_timing_candidates"] = None
                        clean["timing_resolution_status"] = "SELECTED"
                        clean["timing_selection_attempted"] = True

        # The raw customer message is authoritative for timing. The extractor
        # may suggest a canonical slot, but it cannot override an explicit
        # range/period that does not exist in the active course catalog.
        from src.core.helpers.schedule_engine import resolve_catalog_batch_semantics
        raw_timing_preview = resolve_catalog_batch_semantics(active_cid, raw_text=text)
        raw_timing_attempt = raw_timing_preview.get("status") != "NONE"
        AFFIRMATIVE_AGREEMENT_REGEX = re.compile(
            r"^(?:ok|okay|thk|thik|theek|sahi|done|hnji|haan|ha|yes|yep|sure|fine|alright|cool|proceed|perfect|chalega|chlega)"
            r"(?:\s+(?:hai|h|bhai|ji|sir|mam|ok|okay|thk|theek|sahi|kardo|krdo|done|sure|yes|chalega|chlega))*"
            r"[.!?\s]*$",
            re.IGNORECASE,
        )
        is_casual_agreement = bool(AFFIRMATIVE_AGREEMENT_REGEX.match(text.strip()))
        has_time_num = bool(re.search(r'(?<!\d)\d{1,2}(?::\d{2}\s*(?:am|pm)?|\s*(?:am|pm|bje|baje|o\'clock))\b', text, re.IGNORECASE))
        has_bare_time_word = bool(re.search(r'\b(morning|subah|subha|sawere|savere|mrng|evening|shaam|sham|raat|dopahar|afternoon|sbh)\b', text, re.IGNORECASE))
        # WhatsApp shorthand: "10ok", "10done", and "10 book krdo".
        # The catalog resolver remains authoritative; this only opens the
        # timing path so those messages are not discarded before validation.
        timing_stage = s.get("stage") in {
            "DAYS_SELECTED", "ENROLL_ASKED", "TIMING_SELECTED",
            "TEACHER_SELECTED", "PACKAGE_SELECTED"
        }
        has_bare_hour = bool(
            timing_stage
            and re.search(r'(?<!\d)\d{1,2}(?!\d)', text)
        )
        package_candidate = bool(clean.get("selected_package") or clean.get("customer_intent") == "PACKAGE_SELECTION")

        if is_casual_agreement and not has_time_num and not has_bare_time_word:
            if clean.get("customer_intent") == "TIMING_SELECTION":
                clean["customer_intent"] = "OTHER"
            clean["selected_timing"] = None
            clean["timing_ambiguous"] = False
            clean["ambiguous_hour"] = None
            clean["ambiguous_timing_candidates"] = None
            clean["timing_resolution_status"] = "NONE"
            clean["timing_selection_attempted"] = False
            timing_requested = False
        elif (
            clean.get("selected_timing")
            and not raw_timing_attempt
            and (clean.get("timing_resolution_status") == "SELECTED" or clean.get("selected_timing") in course_batches)
        ):
            timing_requested = False
        else:
            timing_requested = bool(
                clean.get("requested_start_24h")
                or clean.get("requested_end_24h")
                or clean.get("requested_timing_period")
                or clean.get("customer_intent") == "TIMING_SELECTION"
                or (clean.get("selected_timing") and not clean.get("question_summary"))
                or has_time_num
                or has_bare_hour
                or has_bare_time_word
                or raw_timing_attempt
            )
            if package_candidate and not (has_time_num or has_bare_time_word):
                timing_requested = False
        # Semantic gate (multilingual LLM judgement, no keywords/regex): the clock-time parser below reads raw digits,
        # so it runs ONLY when the classifier itself found a time in this message. A number it did not read as a time
        # ("Get ₹ 15", "is 99 incl. GST?", "7 days") never becomes a class timing. The old veto waited for the
        # classifier to say "these numbers are not a time"; when it stayed silent, "₹15" became 3 PM, was judged
        # unavailable, and wiped a customer's saved batch right after their QR (917018156374).
        llm_saw_time = bool(
            clean.get("customer_intent") == "TIMING_SELECTION"
            or clean.get("selected_timing") or clean.get("requested_start_24h") or clean.get("requested_end_24h")
            or clean.get("requested_timing_period") or clean.get("timing_period")
            or clean.get("unoffered_timing_mentioned") or clean.get("timing_ambiguous")
        )
        if not llm_saw_time:
            timing_requested = False
        # A time named only to say WHICH teacher / class they are asking about is not their choice of batch.
        if clean.get("time_is_reference_only"):
            timing_requested = False
            # The period too: "evening" + a teacher with one evening batch would book that batch all the same.
            for key in ("selected_timing", "timing_period", "requested_timing_period", "requested_start_24h",
                        "requested_end_24h"):
                clean[key] = None
            clean["timing_ambiguous"] = False
            clean["timing_resolution_status"] = "NONE"
            clean["timing_selection_attempted"] = False
            if clean.get("customer_intent") == "TIMING_SELECTION":
                clean["customer_intent"] = "QUESTION"
        if timing_requested:
            timing_resolution = resolve_catalog_batch_semantics(
                active_cid,
                start_24h=clean.get("requested_start_24h"),
                end_24h=clean.get("requested_end_24h"),
                period=clean.get("timing_period") or clean.get("requested_timing_period"),
                raw_text=text,
            )
            resolution_status = timing_resolution["status"]
            clean["timing_resolution_status"] = resolution_status
            clean["timing_selection_attempted"] = resolution_status != "NONE"

            if resolution_status == "SELECTED":
                clean["selected_timing"] = timing_resolution["timing"]
                clean["timing_ambiguous"] = False
                clean["ambiguous_hour"] = None
                clean["ambiguous_timing_candidates"] = None
                clean["unoffered_type"] = None
                clean["unoffered_value"] = None
                clean["unoffered_timing_mentioned"] = None
            elif resolution_status == "AMBIGUOUS":
                clean["selected_timing"] = None
                clean["timing_ambiguous"] = True
                clean["ambiguous_timing_candidates"] = timing_resolution.get("candidates") or None
                clean["unoffered_type"] = None
                clean["unoffered_value"] = None
                clean["unoffered_timing_mentioned"] = None
                clean["customer_intent"] = "TIMING_SELECTION"
            elif resolution_status in {"MULTIPLE_VALID", "MIXED"}:
                # Several requests must never be reduced to the first/last
                # number. The prompt layer asks the customer to choose one.
                clean["selected_timing"] = None
                clean["timing_ambiguous"] = True
                clean["ambiguous_hour"] = None
                clean["ambiguous_timing_candidates"] = timing_resolution.get("candidates") or None
                clean["invalid_timing_candidates"] = timing_resolution.get("invalid") or None
                clean["unoffered_type"] = None
                clean["unoffered_value"] = None
                clean["unoffered_timing_mentioned"] = None
                clean["customer_intent"] = "TIMING_SELECTION"
            elif resolution_status == "PERIOD_ONLY":
                clean["selected_timing"] = None
                clean["timing_ambiguous"] = False
                clean["ambiguous_timing_candidates"] = timing_resolution.get("candidates") or None
                clean["customer_intent"] = "TIMING_SELECTION"
            elif resolution_status == "UNAVAILABLE":
                clean["selected_timing"] = None
                clean["timing_ambiguous"] = False
                clean["unoffered_type"] = "TIMING"
                clean["unoffered_value"] = text.strip()
                clean["unoffered_timing_mentioned"] = text.strip()
                clean["customer_intent"] = "QUESTION"
            elif resolution_status == "UNRESOLVED":
                clean["selected_timing"] = None
                clean["timing_ambiguous"] = False
                clean["customer_intent"] = "TIMING_SELECTION"

        # Strict canonical package normalization against allowed course packages
        from src.core.coupons import detect_unoffered_duration
        unoffered_dur = detect_unoffered_duration(text, course_id=active_cid or "yoga", allowed_packages=course_pkgs)
        # On the 1 Week Pass journey "7 days" / "1 week" is the pass's own validity, not a request for an unoffered
        # package. The keyword detector alone must not flag it (that would also wipe the pass); the AI still can.
        if unoffered_dur and (s.get("package") or s.get("selected_duration")) == "1 Week Pass" and clean.get("unoffered_type") != "PACKAGE":
            unoffered_dur = None
        if unoffered_dur:
            clean["unoffered_type"] = "PACKAGE"
            clean["unoffered_value"] = unoffered_dur
            clean["selected_package"] = None
            if clean.get("customer_intent") not in ("DISINTEREST", "COMPLAINT"):
                clean["customer_intent"] = "QUESTION"
                clean["question_summary"] = f"Inquiry about {unoffered_dur} package"
        elif clean.get("unoffered_type") == "PACKAGE":
            from src.core.coupons import normalize_package_name
            cand_pkg = normalize_package_name(clean.get("unoffered_value") or clean.get("selected_package"), course_id=active_cid or "yoga")
            if cand_pkg and cand_pkg in course_pkgs:
                clean["unoffered_type"] = None
                clean["unoffered_value"] = None
                clean["selected_package"] = cand_pkg
                clean["customer_intent"] = "PACKAGE_SELECTION"
            else:
                clean["selected_package"] = None
                if clean.get("customer_intent") not in ("DISINTEREST", "COMPLAINT"):
                    clean["customer_intent"] = "QUESTION"
        else:
            raw_pkg = clean.get("selected_package")
            if raw_pkg and isinstance(raw_pkg, str):
                from src.core.coupons import normalize_package_name
                norm_pkg = normalize_package_name(raw_pkg, course_id=active_cid or "yoga")
                clean["selected_package"] = norm_pkg or (raw_pkg if raw_pkg in course_pkgs else None)

        # Universal Semantic Overrides: Active slot selections strictly negate disinterest
        raw_text_course = kb_loader.detect_course_from_text(text, default_course=None)
        from src.core.coupons import detect_package_from_text
        text_teacher = resolve_canonical_teacher(text, course_id=active_cid or None)
        text_pkg = detect_package_from_text(text, course_id=active_cid or "yoga")
        if text_pkg and not clean.get("selected_package"):
            clean["selected_package"] = text_pkg

        has_pkg_question = bool(re.search(r"(\?|kya|kitn[aei]|how much|cost|fees?|what|when|where|kyu|why)", text, re.IGNORECASE))
        if text_pkg and not has_pkg_question and clean.get("customer_intent") not in ("DISINTEREST", "COMPLAINT"):
            clean["is_disinterested"] = False
            clean["customer_intent"] = "PACKAGE_SELECTION"
        text_timing_mentioned = bool(
            re.search(r"\b(\d{1,2}(?::\d{2})?\s*(?:am|pm)|\d{1,2}\s*to\s*\d{1,2}|morning|subah|evening|shaam|sham|dopahar|afternoon|night|raat)\b", text, re.IGNORECASE)
        )
        has_contrastive_slot_in_text = bool(
            (clean.get("selected_timing") and text_timing_mentioned)
            or (clean.get("selected_teacher") and text_teacher)
            or (clean.get("selected_package") and text_pkg)
            or (clean.get("selected_course") and raw_text_course)
        )

        # Future start date detection & disinterest guard
        text_lower = text.lower().strip()
        future_date_patterns = [
            r"\b(?:next\s+month|agle\s+mahine|agle\s+month)\b",
            r"\b(?:next\s+week|agle\s+hafte|agle\s+week)\b",
            r"\b(?:next\s+monday|agle\s+somwar)\b",
            r"\b(?:from\s+)?(\d{1,2}(?:st|nd|rd|th)?\s+(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?))\b",
            r"\b(\d{1,2}\s*(?:tareekh|tarikh|din\s+baad|days?\s+later))\b",
            r"\b(?:kal\s+se|from\s+tomorrow)\b",
            r"\b(?:after\s+\d+\s+days?|\d+\s+din\s+baad)\b",
        ]
        detected_future_date = clean.get("preferred_start_date")
        if not detected_future_date:
            for pat in future_date_patterns:
                m = re.search(pat, text_lower, re.IGNORECASE)
                if m:
                    detected_future_date = m.group(0).strip()
                    break
        if detected_future_date:
            clean["preferred_start_date"] = detected_future_date

        if clean.get("wants_stop_messaging") or data.get("customer_intent") == "STOP_MESSAGING":
            clean["wants_stop_messaging"] = True
            clean["customer_intent"] = "STOP_MESSAGING"
            clean["is_disinterested"] = True
            clean["selected_timing"] = None
            clean["selected_teacher"] = None
            clean["selected_package"] = None
        elif data.get("is_disinterested") or data.get("customer_intent") == "DISINTEREST":
            if has_contrastive_slot_in_text or clean.get("preferred_start_date"):
                clean["is_disinterested"] = False
                if clean.get("selected_timing"):
                    clean["customer_intent"] = "TIMING_SELECTION"
                elif clean.get("selected_package"):
                    clean["customer_intent"] = "PACKAGE_SELECTION"
                elif clean.get("selected_teacher"):
                    clean["customer_intent"] = "TEACHER_SELECTION"
                elif clean.get("selected_course"):
                    clean["customer_intent"] = "COURSE_SELECTION"
                elif clean.get("preferred_start_date"):
                    clean["customer_intent"] = "QUESTION"
            else:
                clean["is_disinterested"] = True
                clean["customer_intent"] = "DISINTEREST"
                clean["selected_timing"] = None
                clean["selected_teacher"] = None
                clean["selected_package"] = None
        else:
            if clean.get("selected_timing") or clean.get("selected_teacher") or clean.get("selected_package") or (clean.get("selected_course") and raw_text_course):
                clean["is_disinterested"] = False
                if clean.get("customer_intent") in ("OTHER", None):
                    if clean.get("selected_timing"):
                        clean["customer_intent"] = "TIMING_SELECTION"
                    elif clean.get("selected_teacher"):
                        clean["customer_intent"] = "TEACHER_SELECTION"
                    elif clean.get("selected_package"):
                        clean["customer_intent"] = "PACKAGE_SELECTION"
                    elif clean.get("selected_course"):
                        clean["customer_intent"] = "COURSE_SELECTION"

        # Strict canonical teacher normalization against allowed course teachers
        raw_teacher = clean.get("selected_teacher")
        matched_teacher = None
        if raw_teacher and isinstance(raw_teacher, str):
            matched_teacher = resolve_canonical_teacher(raw_teacher, course_id=active_cid or None)
        if not matched_teacher and clean.get("customer_intent") not in ("DISINTEREST", "COMPLAINT"):
            # Check if user named an instructor in text (including when asking question or requesting demo)
            matched_teacher = resolve_canonical_teacher(text, course_id=active_cid or None)

        is_student_settled = bool(
            is_payment_verified(s)
            or s.get("awaiting_email_fulfillment")
        )
        if is_student_settled:
            # Paid/enrolled students cannot have random handles or queries treated as unoffered slots
            if clean.get("unoffered_type") in ("TEACHER", "TIMING", "PACKAGE"):
                clean["unoffered_type"] = None
                clean["unoffered_value"] = None
                clean["unoffered_timing_mentioned"] = None
        elif clean.get("unoffered_type") == "TEACHER":
            clean["selected_teacher"] = None
            if clean.get("customer_intent") not in ("DISINTEREST", "COMPLAINT"):
                clean["customer_intent"] = "QUESTION"
        elif raw_teacher and not matched_teacher and course_teachers:
            clean["unoffered_type"] = "TEACHER"
            clean["unoffered_value"] = raw_teacher
            clean["selected_teacher"] = None
            if clean.get("customer_intent") not in ("DISINTEREST", "COMPLAINT"):
                clean["customer_intent"] = "QUESTION"
                clean["question_summary"] = f"Inquiry about instructor {raw_teacher}"
        else:
            clean["selected_teacher"] = matched_teacher or (raw_teacher if raw_teacher in course_teachers else None)
            if clean.get("selected_teacher") and clean.get("customer_intent") in ("QUESTION", "OTHER") and not clean.get("wants_demo"):
                clean["customer_intent"] = "TEACHER_SELECTION"

# Sync unoffered timing mentioned with unoffered_value
        if clean.get("unoffered_type") == "TIMING" and not clean.get("unoffered_timing_mentioned"):
            clean["unoffered_timing_mentioned"] = clean.get("unoffered_value")
        elif clean.get("unoffered_timing_mentioned") and not clean.get("unoffered_type"):
            clean["unoffered_type"] = "TIMING"
            clean["unoffered_value"] = clean.get("unoffered_timing_mentioned")

        # Guard: Unoffered timing MUST have a digit (e.g. '3', '3pm', '11-12'). General words like 'timings', 'ladies timings', or 'schedule' are schedule inquiries, NOT unoffered timings!
        if clean.get("unoffered_type") == "TIMING":
            t_val = str(clean.get("unoffered_value") or clean.get("unoffered_timing_mentioned") or "")
            if not any(char.isdigit() for char in t_val):
                clean["unoffered_type"] = None
                clean["unoffered_value"] = None
                clean["unoffered_timing_mentioned"] = None
                if clean.get("customer_intent") not in ("DISINTEREST", "COMPLAINT"):
                    clean["customer_intent"] = "QUESTION"
                    clean["question_summary"] = "Inquiry about batch timings"

        # Strict canonical day normalization against allowed course days
        raw_day = clean.get("selected_days")
        matched_day = None
        if raw_day and isinstance(raw_day, str):
            from src.core.helpers.schedule_engine import normalize_day_string
            matched_day = normalize_day_string(raw_day)
        elif not raw_day and clean.get("customer_intent") not in ("QUESTION", "DISINTEREST", "COMPLAINT"):
            from src.core.helpers.schedule_engine import normalize_day_string
            matched_day = normalize_day_string(text)

        clean["selected_days"] = matched_day
        if matched_day and clean.get("customer_intent") in ("QUESTION", "OTHER"):
            clean["customer_intent"] = "DAY_SELECTION"

        # The LLM alone decides the course (it sees the Active Course + history).
        # Keyword matching runs only in the except-block fallback below.
        llm_course = clean.get("selected_course")
        chosen_course = None
        if llm_course:
            entry = kb_loader.get_catalog_entry(str(llm_course))
            if entry:
                chosen_course = entry["id"]

        if chosen_course:
            clean["selected_course"] = chosen_course
            # If a valid catalog course is identified, it is OFFERED - clear any unoffered course flag!
            if clean.get("unoffered_type") == "COURSE":
                clean["unoffered_type"] = None
                clean["unoffered_value"] = None

        # Guard: If unoffered_type was set to COURSE, check if the value matches ANY course in our catalog
        if clean.get("unoffered_type") == "COURSE":
            u_course = str(clean.get("unoffered_value") or "").strip()
            cat_entry = kb_loader.detect_course_from_text(u_course, default_course=None) or kb_loader.get_catalog_entry(u_course)
            if cat_entry:
                c_id = cat_entry["id"] if isinstance(cat_entry, dict) else cat_entry
                clean["selected_course"] = c_id
                clean["unoffered_type"] = None
                clean["unoffered_value"] = None
            elif clean.get("selected_course"):
                clean["unoffered_type"] = None
                clean["unoffered_value"] = None

        # Final timing authority: legacy extractor normalization above may
        # reinterpret malformed alternatives (for example, "56" as 5 PM).
        # Re-validate the original message after all legacy paths and make
        # the catalog resolver's decision immutable for this turn.
        from src.core.helpers.schedule_engine import resolve_catalog_batch_semantics
        final_timing = (
            resolve_catalog_batch_semantics(active_cid, raw_text=text)
            if timing_requested else {"status": "NONE"}
        )
        final_status = final_timing.get("status")
        if final_status in {"MULTIPLE_VALID", "MIXED"}:
            clean["selected_timing"] = None
            clean["timing_ambiguous"] = True
            clean["ambiguous_hour"] = None
            clean["ambiguous_timing_candidates"] = final_timing.get("candidates") or None
            clean["invalid_timing_candidates"] = final_timing.get("invalid") or None
            clean["unoffered_type"] = None
            clean["unoffered_value"] = None
            clean["unoffered_timing_mentioned"] = None
            clean["timing_resolution_status"] = final_status
            clean["timing_selection_attempted"] = True
            clean["customer_intent"] = "TIMING_SELECTION"
        elif final_status == "SELECTED":
            clean["selected_timing"] = final_timing.get("timing")
            clean["timing_ambiguous"] = False
            clean["ambiguous_hour"] = None
            clean["ambiguous_timing_candidates"] = None
            clean["invalid_timing_candidates"] = None
            clean["unoffered_type"] = None
            clean["unoffered_value"] = None
            clean["unoffered_timing_mentioned"] = None
            clean["timing_resolution_status"] = "SELECTED"
            clean["timing_selection_attempted"] = True
            clean["customer_intent"] = "TIMING_SELECTION"
        elif final_status == "UNAVAILABLE":
            clean["selected_timing"] = None
            clean["timing_ambiguous"] = False
            clean["ambiguous_hour"] = None
            clean["ambiguous_timing_candidates"] = None
            clean["invalid_timing_candidates"] = final_timing.get("invalid") or None
            clean["unoffered_type"] = "TIMING"
            clean["unoffered_value"] = ", ".join(str(v) for v in (final_timing.get("invalid") or [])) or text.strip()
            clean["unoffered_timing_mentioned"] = clean["unoffered_value"]
            clean["timing_resolution_status"] = "UNAVAILABLE"
            clean["timing_selection_attempted"] = True
            clean["customer_intent"] = "QUESTION"

        # "The app shows less", "my friend paid 500", "last price?" is a question about the price: never a refusal, an
        # off-topic message or a package choice. What a refund demand, opt-out, payment claim, request for a person or an
        # existing student gets today does not change.
        if clean["wants_other_price"]:
            if (is_student_settled or clean["is_complaint_or_refund"] or clean["wants_stop_messaging"]
                    or clean["claims_payment_or_enrollment"] or clean["requests_human_agent"]
                    or data.get("customer_intent") == "AGENT_REQUEST"):
                clean["wants_other_price"] = False
            else:
                from src.core.pricing_engine import is_listed_price
                clean["other_price_is_listed"] = is_listed_price(
                    clean["other_price_amount"], clean.get("selected_course") or active_cid, clean.get("selected_package"))
                clean["is_disinterested"] = clean["is_out_of_scope"] = False
                clean["selected_package"] = None
                if clean.get("unoffered_type") == "PACKAGE":  # would wipe the package they already chose
                    clean["unoffered_type"] = clean["unoffered_value"] = None
                if clean["customer_intent"] in ("DISINTEREST", "COMPLAINT", "OUT_OF_SCOPE", "PACKAGE_SELECTION", "OTHER"):
                    clean["customer_intent"] = "QUESTION"

        if any(clean.get(k) for k in (  # it also says something real: never noise
            "wants_stop_messaging", "is_complaint_or_refund", "claims_payment_or_enrollment",
            "requests_human_agent", "wants_phone_call", "wants_one_on_one", "wants_other_price",
            "selected_course", "selected_timing", "selected_package", "requests_qr",
        )):
            clean["spam_signal"] = "none"

        return clean
    except Exception as e:
        print(f"[intent_classifier] Extractor error (falling back to safe defaults): {e}")
        flags = _empty_flags()
        flags["wants_one_on_one"] = is_one_on_one_request(text)
        try:
            from src.core import kb_loader
            from src.core.helpers import resolve_canonical_teacher
            detected_course = kb_loader.detect_course_from_text_fallback(text, default_course=None)
            if detected_course:
                flags["selected_course"] = detected_course

            # Timing fallback matching
            cid_for_timing = detected_course or active_cid or s.get("course") or "yoga"
            batches_for_fallback = [b.get("time_12h", "").strip() for b in kb_loader.get_available_timings(cid_for_timing)]
            raw_t = text.strip().lower()
            clean_t = raw_t.replace(" ", "").replace("-", "to")
            if clean_t.isdigit():
                t_hr = int(clean_t)
                cands = list(dict.fromkeys([b for b in batches_for_fallback if b.startswith(f"{t_hr}:") or b.startswith(f"0{t_hr}:")]))
                has_am_f = any("am" in c.lower() for c in cands)
                has_pm_f = any("pm" in c.lower() for c in cands)
                if len(cands) == 1 or (not (has_am_f and has_pm_f) and cands):
                    flags["selected_timing"] = cands[0]
                    flags["timing_ambiguous"] = False
                    flags["customer_intent"] = "TIMING_SELECTION"
                elif len(cands) > 1 and has_am_f and has_pm_f:
                    p_hint = (s.get("timing_period") or "").lower()
                    if p_hint in ("evening", "afternoon", "pm"):
                        pm_c = [c for c in cands if "pm" in c.lower()]
                        flags["selected_timing"] = pm_c[0] if pm_c else cands[0]
                        flags["timing_ambiguous"] = False
                    elif p_hint in ("morning", "am"):
                        am_c = [c for c in cands if "am" in c.lower()]
                        flags["selected_timing"] = am_c[0] if am_c else cands[0]
                        flags["timing_ambiguous"] = False
                    else:
                        flags["timing_ambiguous"] = True
                        flags["ambiguous_hour"] = t_hr
                        flags["ambiguous_timing_candidates"] = cands
                        flags["selected_timing"] = None
                    flags["customer_intent"] = "TIMING_SELECTION"
            elif any(w in clean_t for w in ["am", "pm", "to"]):
                for b in batches_for_fallback:
                    b_clean = b.lower().replace(" ", "").replace(":00", "")
                    if clean_t in b_clean or clean_t == b_clean:
                        flags["selected_timing"] = b
                        flags["customer_intent"] = "TIMING_SELECTION"
                        break

            # Package fallback matching
            from src.core.coupons import normalize_package_name
            norm_p = normalize_package_name(text, course_id=cid_for_timing)
            if norm_p:
                flags["selected_package"] = norm_p
                flags["customer_intent"] = "PACKAGE_SELECTION"

            detected_teacher = resolve_canonical_teacher(text, course_id=detected_course)
            if detected_teacher:
                flags["selected_teacher"] = detected_teacher
                flags["customer_intent"] = "TEACHER_SELECTION"
            from src.core.helpers import normalize_day_string
            detected_day = normalize_day_string(text)
            if detected_day:
                flags["selected_days"] = detected_day
                if flags.get("customer_intent") in ("QUESTION", "OTHER"):
                    flags["customer_intent"] = "DAY_SELECTION"
            # Future date fallback detection
            future_date_patterns = [
                r"\b(?:next\s+month|agle\s+mahine|agle\s+month)\b",
                r"\b(?:next\s+week|agle\s+hafte|agle\s+week)\b",
                r"\b(?:next\s+monday|agle\s+somwar)\b",
                r"\b(?:from\s+)?(\d{1,2}(?:st|nd|rd|th)?\s+(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?))\b",
                r"\b(\d{1,2}\s*(?:tareekh|tarikh|din\s+baad|days?\s+later))\b",
                r"\b(?:kal\s+se|from\s+tomorrow)\b",
                r"\b(?:after\s+\d+\s+days?|\d+\s+din\s+baad)\b",
            ]
            for pat in future_date_patterns:
                m = re.search(pat, text.lower(), re.IGNORECASE)
                if m:
                    flags["preferred_start_date"] = m.group(0).strip()
                    flags["is_disinterested"] = False
                    break

            if re.search(r"\b(stop\s*(?:sending)?\s*(?:msg|msgs|message|messages)|don'?t\s*(?:send)?\s*(?:msg|msgs|message|messages|text)|(?:msg|message|messages?)\s*mat\s*(?:bhejo|karo|send)|(?:irritat(?:e|ing)|disturb|pareshan|dimag)\s*mat|stop\s*disturbing|bar\s*bar\s*(?:msg|message)|dobara\s*(?:msg|message)\s*mat|unsubscribe|remove\s*my\s*number|stop\s*texting|please\s*stop)\b", text, re.IGNORECASE):
                flags["wants_stop_messaging"] = True
                flags["customer_intent"] = "STOP_MESSAGING"
                flags["is_disinterested"] = True

            if kb_loader.is_app_link_request_fallback(text):
                flags["customer_intent"] = "APP_LINK_REQUEST"
            if re.search(r"\b(app guide|app video|download video|how to download|app kaise download|how to install)\b", text, re.IGNORECASE):
                flags["wants_app_guide"] = True
                flags["wants_app_video_guide"] = True
            if re.search(r"\b(trial video|trial guide|how to book trial|trial booking video)\b", text, re.IGNORECASE):
                flags["wants_trial_guide"] = True
                flags["wants_trial_video_guide"] = True
            if re.search(r"\b(qr|qr code|scanner|scan|upi id|payment link|pay link|send link|bhejo qr|scanner bhejo|pay online|payment qr|how to pay|where to pay)\b", text, re.IGNORECASE):
                flags["customer_intent"] = "PAYMENT_REQUEST"
            if re.search(r"\b(paid|already paid|payment done|pay kar diya|payment ho gaya|transfer kar diya|paise bhej diye|fees de di)\b", text, re.IGNORECASE):
                flags["customer_intent"] = "PAYMENT_CLAIM"
                flags["claims_payment_or_enrollment"] = True
            if re.search(r"\b(show\s*n[hi]h?[i]?\s*ho|n[hi]h?[i]?\s*dikh|not\s*showing|classes?\s*(?:n[hi]h?[i]?|show)|batch\s*(?:n[hi]h?[i]?|show)|cannot\s*see|not\s*able\s*to\s*access|class\s*kahan|kaha\s*se\s*join)\b", text, re.IGNORECASE):
                flags["customer_intent"] = "CLASSES_NOT_SHOWING"
                flags["cannot_access_classes"] = True
            if any(w in text.lower() for w in ["demo", "sample", "preview"]):
                flags["wants_demo"] = True
        except Exception:
            pass
        return flags


def is_app_link_request(text: str) -> bool:
    """Backward compatibility helper for app link check."""
    t = (text or "").lower()
    return any(w in t for w in ["app link", "download link", "play store", "app store", "send link", "link bhejo", "link do"])


def apply_extraction_to_state(state: Dict[str, Any], flags: Dict[str, Any]) -> Dict[str, Any]:
    import re
    """
    Merges classifier flags into persistent session state cleanly and monotonically.
    Guarantees:
    1. Zero regression: previously confirmed slots (timing, teacher, package, fee)
       are NEVER overwritten by None, empty strings, questions, disinterest, or casual turns.
    2. Course switching: switching course resets course-specific slots cleanly only
       when the course truly changes.
    3. Deterministic pricing: when package duration is selected, fee is calculated
       via pricing_engine with exact GST and total payable (zero LLM math).
    4. Monotonic stage progression: stage only advances forward via advance_stage().
    """
    from src.state.chat_state import advance_stage
    from src.core import kb_loader
    from src.core.helpers import calculate_exact_fee, resolve_canonical_teacher

    new_state = dict(state)
    intent = flags.get("customer_intent") or "QUESTION"
    is_selection_turn = intent not in ("QUESTION", "OTHER", "DISINTEREST", "COMPLAINT", "GREETING", "AGENT_REQUEST", "PHONE_CALL_REQUEST")

    # RULE 2 (POST-PAYMENT IMMUTABILITY):
    # Pre-Payment (payment_status != 'PAID' and stage != 'ENROLLED'): Unlimited modifications allowed.
    # Post-Payment (payment_status == 'PAID' or stage == 'ENROLLED'): Zero course modification via chat.
    # Course, timing, teacher, days, and package slots are strictly immutable in the database session.
    is_paid = is_payment_verified(new_state)
    if is_paid:
        cand_course = flags.get("selected_course")
        is_switching_course = False
        if cand_course:
            entry = kb_loader.get_catalog_entry(cand_course)
            cid_cand = entry["id"] if entry else (kb_loader.detect_course_from_text(cand_course) or None)
            if cid_cand and cid_cand != new_state.get("course"):
                is_switching_course = True

        if not is_switching_course:
            # The classifier read the meaning (any language): a paid student asked for a slot other than the booked one.
            # Nothing can change after payment, so the handler sends Customer Support instead of an AI reply.
            def booked(*keys):
                return next((new_state[k] for k in keys if new_state.get(k)), None)
            raw_teacher = flags.get("selected_teacher")
            asked = (
                (flags.get("selected_timing") or flags.get("unoffered_timing_mentioned"), booked("timing", "selected_timing")),
                (raw_teacher and (resolve_canonical_teacher(raw_teacher, new_state.get("course")) or raw_teacher),
                 booked("selected_teacher", "teacher")),
                (flags.get("selected_days"), booked("days", "selected_days")),
                (flags.get("selected_package"), booked("package", "selected_duration")),
            )
            flags = dict(flags)
            # A QUESTION that merely mentions another duration / time ("app me 3 month ka 1200 dikha raha") is not a change request.
            flags["paid_change_requested"] = bool(flags.get("wants_schedule_change")) or (
                is_selection_turn and any(want and want != have for want, have in asked))
            # The start date is fixed at payment too: never saved afterwards (the Gmail staging payload reads it, so a
            # new date would silently move a paid enrollment). Not compared like the slots above: the classifier keeps
            # echoing a date from the transcript on later turns; asking to change it is wants_schedule_change.
            flags["preferred_start_date"] = None
            flags["selected_course"] = None
            flags["selected_timing"] = None
            flags["unoffered_timing_mentioned"] = None
            flags["selected_teacher"] = None
            flags["selected_days"] = None
            flags["selected_package"] = None

        if flags.get("cannot_access_classes") or flags.get("customer_intent") == "CLASSES_NOT_SHOWING":
            new_state["classes_not_showing"] = True
            if not new_state.get("student_email"):
                new_state["awaiting_email_fulfillment"] = True

    # 1. Course Selection / Switching
    if flags.get("selected_course"):
        raw_c = flags["selected_course"]
        entry = kb_loader.get_catalog_entry(raw_c)
        cand_course = entry["id"] if entry else (kb_loader.detect_course_from_text(raw_c) or None)
        old_course = new_state.get("course")
        has_choices = any(new_state.get(k) for k in (
            "timing", "selected_timing", "selected_teacher", "teacher", "days", "selected_days", "package", "selected_duration"))
        if cand_course and old_course and old_course != cand_course and intent == "QUESTION" and has_choices:
            # A QUESTION naming another course ("Bollywood bhi sikhate ho?") is not a switch once the lead has chosen
            # a batch here: keep the active course and its choices; the reply answers from the other-courses rule.
            # A real switch ("Bollywood join karna hai") comes as a selection intent. Leads with no choices yet
            # still switch on a question, so "yoga ki timing?" from a Kathak-ad lead keeps working.
            cand_course = None
        if cand_course:
            if old_course and old_course != cand_course:
                # User switched course! Reset course-specific slots unless new ones arrived in the same turn
                if not flags.get("selected_timing"):
                    new_state["timing"] = None
                    new_state["selected_timing"] = None
                    new_state["timing_period"] = None
                    new_state["stage"] = "NEW"
                new_state["auto_assigned_slot_note"] = None
                new_state["teacher_timing_conflict"] = None
                if not flags.get("selected_teacher"):
                    new_state["selected_teacher"] = None
                    new_state["teacher"] = None
                if not flags.get("selected_days"):
                    new_state["days"] = None
                    new_state["selected_days"] = None
                    new_state["days_code"] = None
                if not flags.get("selected_package"):
                    new_state["package"] = None
                    new_state["selected_duration"] = None
                    new_state["fee"] = None
                    new_state["base_fee"] = None
                    new_state["offer_fee"] = None
                    new_state["gst_amount"] = None
                    new_state["gst_percentage"] = None
            new_state["course"] = cand_course

    active_course = new_state.get("course")
    if kb_loader.is_app_only(active_course):
        # No batches / packages exist in our data for this course: nothing the customer names is a real slot.
        flags = {**flags, "selected_timing": None, "unoffered_timing_mentioned": None, "selected_teacher": None,
                 "selected_days": None, "selected_package": None, "timing_resolution_status": "NONE",
                 "timing_selection_attempted": False}
    unresolved_time = bool(
        (flags.get("timing_selection_attempted") and flags.get("timing_resolution_status") in {
            "UNAVAILABLE", "AMBIGUOUS", "PERIOD_ONLY", "UNRESOLVED", "MULTIPLE_VALID", "MIXED"})
        or flags.get("timing_ambiguous")
    )
    if unresolved_time and (new_state.get("timing") or new_state.get("selected_timing")):
        # A time that matches no real batch never erases a saved batch (timing, teacher, package all stay): the reply
        # says that time is not available (unoffered_* flags are kept for it). Only a real new batch replaces it.
        flags = {**flags, "timing_resolution_status": "NONE", "timing_selection_attempted": False,
                 "timing_ambiguous": False, "ambiguous_hour": None, "ambiguous_timing_candidates": None,
                 "invalid_timing_candidates": None}
    if flags.get("timing_resolution_status") != "NONE":
        new_state["timing_resolution_status"] = flags.get("timing_resolution_status")

    # 2. Timing Slot Merge (Only on selection turns or when explicitly provided)
    if flags.get("timing_selection_attempted") and flags.get("timing_resolution_status") in {
        "UNAVAILABLE", "AMBIGUOUS", "PERIOD_ONLY", "UNRESOLVED", "MULTIPLE_VALID", "MIXED"
    } and not is_paid:
        # A new timing attempt supersedes stale pre-payment timing state. Keep
        # the customer at the timing step; never let the old slot drive teacher
        # or package progression after a correction.
        new_state["timing"] = None
        new_state["selected_timing"] = None
        new_state["timing_ambiguous"] = flags.get("timing_ambiguous", False)
        new_state["ambiguous_hour"] = flags.get("ambiguous_hour")
        new_state["ambiguous_timing_candidates"] = flags.get("ambiguous_timing_candidates")
        new_state["selected_teacher"] = None
        new_state["teacher"] = None
        new_state["package"] = None
        new_state["selected_duration"] = None
        new_state["fee"] = None
        new_state["base_fee"] = None
        new_state["offer_fee"] = None
        new_state["gst_amount"] = None
        new_state["gst_percentage"] = None
        new_state["timing_resolution_status"] = flags.get("timing_resolution_status")
        new_state["stage"] = "ENROLL_ASKED"
    elif flags.get("timing_ambiguous"):
        new_state["timing_ambiguous"] = True
        new_state["ambiguous_hour"] = flags.get("ambiguous_hour")
        new_state["ambiguous_timing_candidates"] = flags.get("ambiguous_timing_candidates")
        new_state["timing"] = None
        new_state["selected_timing"] = None
    elif flags.get("selected_timing"):
        new_state["timing_ambiguous"] = False
        new_state["ambiguous_hour"] = None
        new_state["ambiguous_timing_candidates"] = None
    if flags.get("timing_period"):
        new_state["timing_period"] = flags["timing_period"]
        # If teacher is already known, evaluate dynamic constraints immediately
        curr_teacher = new_state.get("selected_teacher") or new_state.get("teacher")
        if active_course and curr_teacher and not new_state.get("timing") and not is_paid:
            from src.core.helpers.schedule_engine import resolve_teacher_timing_constraints
            c_res = resolve_teacher_timing_constraints(
                active_course, teacher=curr_teacher, period=flags["timing_period"]
            )
            if c_res.get("auto_assigned_timing"):
                new_state["timing"] = c_res["auto_assigned_timing"]
                new_state["selected_timing"] = c_res["auto_assigned_timing"]
                new_state["auto_assigned_slot_note"] = c_res.get("constraint_note")
                new_state["stage"] = advance_stage(new_state.get("stage", "NEW"), "TIMING_SELECTED")

    if flags.get("selected_timing") and is_selection_turn:
        old_timing = new_state.get("timing") or new_state.get("selected_timing")
        new_timing = flags["selected_timing"]
        new_state["timing"] = new_timing
        new_state["selected_timing"] = new_timing

        # Check teacher compatibility against the newly selected timing
        curr_teacher = new_state.get("selected_teacher") or new_state.get("teacher")
        if curr_teacher and active_course:
            from src.core.helpers.schedule_engine import get_slots_for_teacher, extract_time_tokens
            t_slots = get_slots_for_teacher(active_course, curr_teacher)
            c_hr, c_merid = extract_time_tokens(new_timing)
            teaches_new = any(
                extract_time_tokens(s.get("time_12h")) == (c_hr, c_merid)
                for s in t_slots
                if c_hr is not None
            )
            if not teaches_new:
                from src.core.helpers.schedule_engine import get_teachers_for_slot
                timing_teachers = get_teachers_for_slot(active_course, new_timing)
                if timing_teachers:
                    new_state["teacher_timing_conflict"] = {
                        "requested_timing": new_timing,
                        "current_teacher": curr_teacher,
                        "timing_teachers": timing_teachers,
                    }
                    # Keep selected_teacher, do NOT silently switch without asking the customer
                    new_state["timing"] = None
                    new_state["selected_timing"] = None
                else:
                    new_state["selected_teacher"] = None
                    new_state["teacher"] = None
                    new_state["days"] = None
                    new_state["selected_days"] = None
                    new_state["days_code"] = None
                    new_state["stage"] = "TIMING_SELECTED"
        else:
            new_state["stage"] = advance_stage(new_state.get("stage", "NEW"), "TIMING_SELECTED")
    # (An unavailable time mentioned this turn no longer clears anything: a saved batch stays, see above.)

    # 3. Teacher Slot Merge (On selection turns OR when teacher is explicitly mentioned / demo requested)
    teacher_flag = flags.get("selected_teacher")
    # Ground the LLM's teacher in what the customer actually typed: it has returned "Ms. Madhuri" for "vibha",
    # and that wrong teacher wiped the chosen 7 PM timing via the conflict check below.
    if teacher_flag and active_course and not is_paid:
        from src.core.helpers.schedule_engine import teacher_named_in_text
        typed_teacher = teacher_named_in_text(flags.get("_raw_text") or "", active_course)
        current_teacher = new_state.get("selected_teacher") or new_state.get("teacher")
        if typed_teacher:
            teacher_flag = typed_teacher
        elif (
            current_teacher
            and resolve_canonical_teacher(teacher_flag, course_id=active_course) != current_teacher
            and intent != "TEACHER_SELECTION"
            and not flags.get("wants_demo")
        ):
            teacher_flag = None  # LLM switched teacher on a turn where the customer named / chose no teacher
    timing_unresolved = flags.get("timing_selection_attempted") and flags.get("timing_resolution_status") in {
        "UNAVAILABLE", "AMBIGUOUS", "PERIOD_ONLY", "UNRESOLVED", "MULTIPLE_VALID", "MIXED"
    }
    if teacher_flag and not timing_unresolved and (
        is_selection_turn or flags.get("wants_demo") or not new_state.get("selected_teacher")
    ):
        resolved = resolve_canonical_teacher(teacher_flag, course_id=active_course)
        teacher_val = resolved or teacher_flag
        new_state["selected_teacher"] = teacher_val
        new_state["teacher"] = teacher_val
        new_state["stage"] = advance_stage(new_state.get("stage", "NEW"), "TEACHER_SELECTED")

        # Deterministic Auto-Binding of Timing & Reverse Conflict Check
        if active_course and teacher_val and not is_paid:
            current_timing = new_state.get("timing") or new_state.get("selected_timing")
            from src.core.helpers.schedule_engine import resolve_teacher_timing_constraints
            c_res = resolve_teacher_timing_constraints(
                active_course, teacher=teacher_val, timing=current_timing, period=new_state.get("timing_period")
            )
            if c_res.get("is_conflict"):
                # New teacher does not teach current timing! Invalidate timing and dependent slots
                new_state["timing"] = None
                new_state["selected_timing"] = None
                new_state["days"] = None
                new_state["selected_days"] = None
                new_state["days_code"] = None
                new_state["auto_assigned_slot_note"] = c_res.get("constraint_note")
            # Asking about a teacher (their video, experience) must not book that teacher's only batch for them.
            elif c_res.get("auto_assigned_timing") and not current_timing and is_selection_turn:
                new_state["timing"] = c_res["auto_assigned_timing"]
                new_state["selected_timing"] = c_res["auto_assigned_timing"]
                new_state["auto_assigned_slot_note"] = c_res.get("constraint_note")
                new_state["stage"] = advance_stage(new_state.get("stage", "NEW"), "TIMING_SELECTED")

    # Deterministic Auto-Binding of Single Teacher from Timing:
    active_timing = new_state.get("timing") or new_state.get("selected_timing")
    if active_course and active_timing and not new_state.get("selected_teacher") and not is_paid:
        from src.core.helpers.schedule_engine import resolve_teacher_timing_constraints
        t_res = resolve_teacher_timing_constraints(active_course, timing=active_timing)
        if t_res.get("auto_assigned_teacher"):
            auto_t = t_res["auto_assigned_teacher"]
            new_state["selected_teacher"] = auto_t
            new_state["teacher"] = auto_t
            new_state["auto_assigned_slot_note"] = t_res.get("constraint_note")
            new_state["stage"] = advance_stage(new_state.get("stage", "NEW"), "TEACHER_SELECTED")

    # 3.5 Days Slot Merge & Deterministic Auto-Binding
    # A. Explicit day selection from customer
    if flags.get("selected_days"):
        from src.core.helpers.schedule_engine import normalize_day_string, get_day_code
        norm_d = normalize_day_string(flags["selected_days"])
        if norm_d:
            new_state["days"] = norm_d
            new_state["selected_days"] = norm_d
            new_state["days_code"] = get_day_code(norm_d)
            new_state["stage"] = advance_stage(new_state.get("stage", "NEW"), "DAYS_SELECTED")

    # B. Dynamic Days Auto-Binding vs Confirmation
    # Whenever course is known, check if timing/teacher restricts days to exactly 1 option
    active_timing = new_state.get("timing") or new_state.get("selected_timing")
    active_teacher = new_state.get("selected_teacher") or new_state.get("teacher")

    if active_course and not is_paid:
        from src.core.helpers.schedule_engine import (
            get_available_days_for_batch,
            get_day_code,
            normalize_day_string,
        )
        avail_days = get_available_days_for_batch(
            course_id=active_course,
            timing=active_timing,
            teacher=active_teacher,
        )

        raw_user_text = (flags.get("_raw_text") or "").strip()
        user_stated_day = flags.get("selected_days") or normalize_day_string(raw_user_text)

        if len(avail_days) == 1:
            # AUTO-BIND: Exactly 1 day option exists for this teacher + timing!
            # Automatically bind without asking the user.
            auto_day = avail_days[0]
            new_state["days"] = auto_day
            new_state["selected_days"] = auto_day
            new_state["days_code"] = get_day_code(auto_day)
        elif len(avail_days) > 1:
            # Multiple day options exist for this teacher + timing!
            if user_stated_day and user_stated_day in avail_days:
                # User specified/confirmed one of the valid day options
                new_state["days"] = user_stated_day
                new_state["selected_days"] = user_stated_day
                new_state["days_code"] = get_day_code(user_stated_day)
            elif new_state.get("days") and new_state.get("days") in avail_days:
                # Previously selected day is still valid for this combination
                new_state["selected_days"] = new_state["days"]
                new_state["days_code"] = get_day_code(new_state["days"])
            else:
                # Days ambiguous! Keep None so conversation asks user to confirm
                new_state["days"] = None
                new_state["selected_days"] = None
                new_state["days_code"] = None

    # 4. Package / Duration Slot Merge & Deterministic Pricing
    if flags.get("unoffered_type") == "PACKAGE":
        new_state["package"] = None
        new_state["selected_duration"] = None
        new_state["fee"] = None
        new_state["base_fee"] = None
        new_state["offer_fee"] = None
        new_state["gst_amount"] = None
        new_state["gst_percentage"] = None
    elif flags.get("selected_package") and (is_selection_turn or flags.get("customer_intent") == "PACKAGE_SELECTION" or not bool(re.search(r"(\?|kya|kitn[aei]|how much|cost|fees?)", flags.get("_raw_text", ""), re.IGNORECASE))):
        from src.core.coupons import normalize_package_name
        canonical_pkg = normalize_package_name(flags["selected_package"], course_id=active_course or "yoga")
        pkg_val = canonical_pkg or flags["selected_package"]
        new_state["package"] = pkg_val
        new_state["selected_duration"] = pkg_val
        new_state["stage"] = advance_stage(new_state.get("stage", "NEW"), "PACKAGE_SELECTED")

        # Deterministic fee calculation via pricing engine
        if active_course:
            pricing = calculate_exact_fee(active_course, pkg_val)
            if pricing and "total_payable" in pricing:
                new_state["fee"] = pricing.get("total_payable")
                new_state["base_fee"] = pricing.get("base_price")
                new_state["offer_fee"] = pricing.get("offer_price")
                new_state["gst_amount"] = pricing.get("gst_amount")
                new_state["gst_percentage"] = pricing.get("gst_percentage")

    # 5. App & Profile State Merge
    app_stated = flags.get("app_installed_stated", "unmentioned")
    if app_stated == "confirmed":
        new_state["app_installed"] = True
    elif app_stated == "denied":
        new_state["app_installed"] = False

    profile_stated = flags.get("profile_created_stated", "unmentioned")
    if profile_stated == "confirmed":
        new_state["profile_created"] = True
        new_state["app_installed"] = True
        new_state["stage"] = advance_stage(new_state.get("stage", "NEW"), "PROFILE_COMPLETED")
    elif profile_stated == "denied":
        new_state["profile_created"] = False

    if flags.get("preferred_start_date"):
        from src.services.hono_staging_client import resolve_start_date
        new_state["preferred_start_date"] = flags["preferred_start_date"]
        # Resolved now so "next week" stays anchored to when the customer said it, not to payment day.
        new_state["preferred_start_iso"] = resolve_start_date(flags["preferred_start_date"])

    if flags.get("wants_stop_messaging"):
        new_state["wants_stop_messaging"] = True

    if flags.get("wants_other_price"):  # not a refusal: the refusal engine would hand the chat to an agent
        new_state["refusal_stage"] = 0

    if flags.get("wants_trial"):
        new_state["wants_trial"] = True
    elif flags.get("wants_demo_video") or flags.get("wants_demo"):
        new_state["wants_trial"] = False

    # Language management: Lock selected language until explicitly changed
    from src.core import language_loader

    raw_text = (flags.get("_raw_text") or "").strip()
    explicit_req = flags.get("explicit_language_request")
    matched_explicit = language_loader.match_language(explicit_req) if explicit_req else None
    if not matched_explicit and explicit_req:
        matched_explicit = explicit_req.strip().title()

    # A bare button tap / language name ("Hindi"). Phrases like "talk in Hindi" come from explicit_language_request.
    if not matched_explicit and raw_text:
        matched_explicit = language_loader.match_language(raw_text)

    # [PREVIOUS BEHAVIOR - COMMENTED OUT]:
    # if matched_explicit:
    #     new_state["language"] = matched_explicit
    #     new_state["language_selected"] = True
    # elif not new_state.get("language"):
    #     # Initial fallback if language not yet selected
    #     detected_lang = flags.get("detected_language") or language_loader.get_default_language()
    #     _NATIVE_SCRIPT_MARKERS = (
    #         "devanagari", "telugu", "tamil", "bengali", "gujarati",
    #         "malayalam", "kannada", "odia", "punjabi", "arabic",
    #         "urdu", "thai", "myanmar", "sinhala",
    #     )
    #     if raw_text and all(ord(c) < 256 for c in raw_text):
    #         if detected_lang and any(m in detected_lang.lower() for m in _NATIVE_SCRIPT_MARKERS):
    #             detected_lang = "Hinglish (Latin script)"
    #     new_state["language"] = detected_lang

    _NATIVE_SCRIPT_MARKERS = (
        "devanagari", "telugu", "tamil", "bengali", "gujarati",
        "malayalam", "kannada", "odia", "punjabi", "arabic",
        "urdu", "thai", "myanmar", "sinhala",
    )

    detected_lang = flags.get("detected_language")
    has_native_script = bool(raw_text and any(ord(c) >= 256 for c in raw_text))

    if matched_explicit:
        new_state["language"] = matched_explicit
        new_state["language_selected"] = True
    elif has_native_script and detected_lang:
        # User typed in a native script (e.g. Malayalam, Tamil, Devanagari, Telugu, etc.)
        new_state["language"] = detected_lang
        new_state["language_selected"] = True
    elif flags.get("language_unclear") is True and new_state.get("language"):
        # Too short / neutral to judge ("ok", "5 pm", "yes"): keep the language the customer was already using.
        pass
    elif not new_state.get("language_selected"):
        # Language was not explicitly locked; dynamically adapt to detected language
        detected_lang = detected_lang or new_state.get("language") or language_loader.get_default_language()
        if raw_text and all(ord(c) < 256 for c in raw_text) and detected_lang:
            d_lower = detected_lang.lower()
            if "devanagari" in d_lower:
                detected_lang = "Hinglish (Latin script)"
            elif any(m in d_lower for m in _NATIVE_SCRIPT_MARKERS) and "latin" not in d_lower:
                base_lang = detected_lang.split()[0].title()
                detected_lang = f"{base_lang} (Latin script)"
        new_state["language"] = detected_lang
    # A language the customer chose (language_selected) stays until they explicitly pick another or write in a native script.

    if flags.get("conversation_summary"):
        new_state["conversation_summary"] = flags["conversation_summary"]

    new_state["_last_turn"] = {
        "intent": flags.get("customer_intent"),
        "timing_resolution_status": flags.get("timing_resolution_status", "NONE"),
        "timing_ambiguous": flags.get("timing_ambiguous", False),
        "ambiguous_hour": flags.get("ambiguous_hour"),
        "ambiguous_timing_candidates": flags.get("ambiguous_timing_candidates"),
        "invalid_timing_candidates": flags.get("invalid_timing_candidates"),
        "wants_trial": flags.get("wants_trial", False),
        "wants_pass": flags.get("wants_pass", False),
        "wants_trust_proof": flags.get("wants_trust_proof", False),
        "wants_demo": flags.get("wants_demo", False),
        "wants_app_link": flags.get("wants_app_link", False),
        "wants_app_guide": flags.get("wants_app_guide", False),
        "wants_app_video_guide": flags.get("wants_app_guide", False),
        "wants_trial_guide": flags.get("wants_trial_guide", False),
        "wants_trial_video_guide": flags.get("wants_trial_guide", False),
        "wants_resend_video": flags.get("wants_resend_video", False),
        "requests_human_agent": flags.get("requests_human_agent", False),
        "is_coupon_requested": flags.get("is_coupon_requested", False),
        "is_disinterested": flags.get("is_disinterested", False),
        "is_complaint_or_refund": flags.get("is_complaint_or_refund", False),
        "is_out_of_scope": flags.get("is_out_of_scope", False),
        "question_summary": flags.get("question_summary"),
        "detected_language": flags.get("detected_language"),
        "claims_payment_or_enrollment": flags.get("claims_payment_or_enrollment", False),
        "preferred_start_date": flags.get("preferred_start_date"),
        "wants_stop_messaging": flags.get("wants_stop_messaging", False),
        "wants_one_on_one": flags.get("wants_one_on_one", False),
        "wants_hr": flags.get("wants_hr", False),
        "wants_other_price": flags.get("wants_other_price", False),
        "other_price_is_listed": flags.get("other_price_is_listed", False),
        "spam_signal": flags.get("spam_signal", "none"),
        "cannot_access_classes": flags.get("cannot_access_classes", False),
        "paid_change_requested": flags.get("paid_change_requested", False),
        "unoffered_type": flags.get("unoffered_type"),
        "unoffered_value": flags.get("unoffered_value"),
        "unoffered_timing_mentioned": flags.get("unoffered_timing_mentioned") or (flags.get("unoffered_value") if flags.get("unoffered_type") == "TIMING" else None),
        "conversation_summary": flags.get("conversation_summary"),
    }

    return new_state
