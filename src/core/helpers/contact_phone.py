"""
contact_phone.py — the mobile number of an Instagram / Facebook customer.

WhatsApp leads ARE their phone number (the user key). Instagram / Facebook leads are only an opaque
page-scoped id (`ig_<IGSID>`, `fb_<PSID>`), so they type their number into the chat: before paying (the QR
follow-up asks for it, for the counsellors) or after paying (next to their Gmail). Only that typed answer is
used (never Razorpay's `contact`).

No regex and no text matching: numbers are found by looking at digits, so it works in any language.
"""

import unicodedata
from typing import Optional

META_KEY_PREFIXES = ("ig_", "fb_")
_SEPARATORS = " -.()"
MIN_DIGITS, MAX_DIGITS = 10, 15  # E.164 national + country code


def is_meta_user_key(key) -> bool:
    """True for an Instagram / Facebook user key; False for a WhatsApp number."""
    return str(key or "").startswith(META_KEY_PREFIXES)


def channel_of(key) -> str:
    """'instagram' / 'facebook' / 'whatsapp' for a user key: the `source` stored on the backend's pending enrollment."""
    key = str(key or "")
    return "instagram" if key.startswith("ig_") else "facebook" if key.startswith("fb_") else "whatsapp"


def _is_real_number(digits: str, international: bool) -> Optional[str]:
    """Returns the digits with country code ('91XXXXXXXXXX' for India) or None when it can't be a mobile number."""
    if international:  # typed with a leading '+': country code is already there
        national = digits[2:] if digits.startswith("91") else digits
        ok = MIN_DIGITS <= len(digits) <= MAX_DIGITS and digits[0] != "0"
        if digits.startswith("91") and len(digits) == 12:
            ok = ok and national[0] in "6789"
        return digits if ok and len(set(digits)) > 2 else None
    if len(digits) == 11 and digits[0] == "0":
        digits = digits[1:]
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    if len(digits) == 10 and digits[0] in "6789" and len(set(digits)) > 2:  # Indian mobiles start 6-9
        return "91" + digits
    return None


def parse_mobile_number(text: str) -> Optional[str]:
    """
    The one mobile number typed in `text`, as digits with country code (India: '91XXXXXXXXXX'), else None.
    Accepts "9876543210", "+91 98765-43210", "098765 43210", "mera number 9876543210 hai", Devanagari digits,
    and "+<country code> ..." for other countries. Several different numbers in one message are ambiguous: None.
    Words containing '@' are skipped so digits inside a Gmail address are never read as a number.
    """
    groups, cur = [], ""
    for ch in " ".join(w for w in str(text or "").split() if "@" not in w) + "\0":  # \0 ends the last group
        if ch.isdecimal() or ch in "+" + _SEPARATORS:
            cur += ch
        else:
            if cur:
                groups.append(cur)
            cur = ""
    found = set()
    for g in groups:
        digits = "".join(str(unicodedata.decimal(c)) for c in g if c.isdecimal())
        number = _is_real_number(digits, g.strip(_SEPARATORS).startswith("+")) if digits else None
        if number:
            found.add(number)
    found -= _support_numbers()  # a quoted support number is ours, never the customer's
    return found.pop() if len(found) == 1 else None


def _support_numbers() -> set:
    from src.core.kb_loader import get_support_executives
    return {"".join(c for c in str(e.get("phone") or "") if c.isdecimal()) for e in get_support_executives()}


def looks_like_number_attempt(text: str) -> bool:
    """A message with this many digits was meant as a number: if parse_mobile_number() failed, ask for a retype."""
    return sum(c.isdecimal() for c in str(text or "")) >= 8


# ── Customer-facing lines (English / Hinglish / Hindi, like the rest of the post-payment messages) ──

def _kind(language) -> str:
    lang = str(language or "english").lower()
    if "hindi" in lang and "hinglish" not in lang:
        return "hindi"
    if "hinglish" in lang or "roman" in lang or "latin" in lang:
        return "hinglish"
    return "english"


_EMAIL_WARNING = {
    "english": "⚠️ *Important:* Once shared, this Gmail ID cannot be edited or changed and will be permanently linked to your profile, so please double-check it before sending.",
    "hinglish": "⚠️ *Important:* Ek baar share kiya gaya Gmail edit ya change nahi ho sakta aur aapki profile se permanently link ho jayega, isliye kripya recheck karke hi bhejein.",
    "hindi": "⚠️ *महत्वपूर्ण:* एक बार शेयर किया गया Gmail बदला या एडिट नहीं किया जा सकेगा और आपकी प्रोफाइल से हमेशा के लिए लिंक हो जाएगा, इसलिए कृपया दोबारा जांच कर ही भेजें।",
}
_ASK = {  # (need_email, need_phone) -> line
    "english": {
        (True, True): "To activate your classes, please share your *Gmail ID* and your *10-digit mobile number* right here in this chat: 📧📱👇",
        (True, False): "To activate your classes, please share your *Gmail ID* right here in this chat: 📧👇",
        (False, True): "To activate your classes, please share your *10-digit mobile number* right here in this chat: 📱👇",
    },
    "hinglish": {
        (True, True): "Apni classes ko activate karne ke liye, kripya apna *Gmail ID* aur *10-digit mobile number* yahan chat mein share karein: 📧📱👇",
        (True, False): "Apni classes ko activate karne ke liye, kripya apna *Gmail ID* yahan chat mein share karein: 📧👇",
        (False, True): "Apni classes ko activate karne ke liye, kripya apna *10-digit mobile number* yahan chat mein share karein: 📱👇",
    },
    "hindi": {
        (True, True): "अपनी क्लासेस को एक्टिवेट करने के लिए, कृपया अपना *Gmail ID* और *10 अंकों का मोबाइल नंबर* यहाँ चैट में शेयर करें: 📧📱👇",
        (True, False): "अपनी क्लासेस को एक्टिवेट करने के लिए, कृपया अपना *Gmail ID* यहाँ चैट में शेयर करें: 📧👇",
        (False, True): "अपनी क्लासेस को एक्टिवेट करने के लिए, कृपया अपना *10 अंकों का मोबाइल नंबर* यहाँ चैट में शेयर करें: 📱👇",
    },
}
_GOT = {  # what was just saved
    "email": {
        "english": "✅ Gmail ID noted: **{v}**",
        "hinglish": "✅ Gmail ID note kar liya: **{v}**",
        "hindi": "✅ Gmail ID नोट कर लिया: **{v}**",
    },
    "phone": {
        "english": "✅ Mobile number noted: **{v}**",
        "hinglish": "✅ Mobile number note kar liya: **{v}**",
        "hindi": "✅ मोबाइल नंबर नोट कर लिया: **{v}**",
    },
}
_RETYPE = {
    "english": "I couldn't read that mobile number clearly. 🙏 Please type your 10-digit mobile number again, e.g. *9876543210* 😊",
    "hinglish": "Mobile number clear nahi padh paaye. 🙏 Kripya apna 10-digit mobile number phir se type karein, jaise *9876543210* 😊",
    "hindi": "मोबाइल नंबर साफ़ नहीं पढ़ पाए। 🙏 कृपया अपना 10 अंकों का मोबाइल नंबर दोबारा टाइप करें, जैसे *9876543210* 😊",
}


ASK_NUMBER_ID = "ask_mobile_number"  # in `sent_followup_ids`: this lead has been asked (once per person)

_OFFERS_ASK = {
    "english": "😊 Would you like extra discounts and offers on your classes?\nJust reply with your 10-digit mobile number, and our counsellor will call or WhatsApp you.\n\nYou can also call or message us anytime:\n{contacts}",
    "hinglish": "😊 Kya aapko apni classes par extra discounts aur offers chahiye?\nBas apna 10-digit mobile number yahan reply karein, hamare counsellor aapko call ya WhatsApp karenge.\n\nAap humein kabhi bhi call ya message bhi kar sakte hain:\n{contacts}",
    "hindi": "😊 क्या आपको अपनी क्लासेस पर अतिरिक्त डिस्काउंट और ऑफर्स चाहिए?\nबस अपना 10 अंकों का मोबाइल नंबर यहाँ भेजें, हमारे काउंसलर आपको कॉल या WhatsApp करेंगे।\n\nआप हमें कभी भी कॉल या मैसेज भी कर सकते हैं:\n{contacts}",
}
_OFFERS_THANKS = {
    "english": "✅ Thank you! We have noted your number {v}. Our counsellor will contact you soon. 😊",
    "hinglish": "✅ Thank you! Aapka number {v} note kar liya hai. Hamare counsellor aapse jaldi contact karenge. 😊",
    "hindi": "✅ धन्यवाद! आपका नंबर {v} नोट कर लिया है। हमारे काउंसलर आपसे जल्द संपर्क करेंगे। 😊",
}


def ask_number_for_offers(language, contacts: str) -> str:
    """The Instagram / Facebook QR reminder that asks for their number; `contacts` is the support team list."""
    return _OFFERS_ASK[_kind(language)].format(contacts=contacts)


def offer_number_thanks(language, value: str) -> str:
    return _OFFERS_THANKS[_kind(language)].format(v=value)


def ask_missing_details(language, need_email: bool, need_phone: bool) -> str:
    """The line asking for what is still missing, plus the permanent-link warning whenever a Gmail is asked."""
    kind = _kind(language)
    line = _ASK[kind][(need_email, need_phone)]
    return f"{line}\n\n{_EMAIL_WARNING[kind]}" if need_email else line


def noted(language, what: str, value: str) -> str:
    """'✅ Gmail ID noted: x' / '✅ Mobile number noted: 91...' (what is 'email' or 'phone')."""
    return _GOT[what][_kind(language)].format(v=value)


def retype_number_reply(language) -> str:
    return _RETYPE[_kind(language)]
