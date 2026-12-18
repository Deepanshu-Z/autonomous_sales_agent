"""Self-check: everyday short words never lock a customer into another language (real case: "Ab" -> Punjabi).
Run: python scripts/check_language_match.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from src.core.intent_classifier import apply_extraction_to_state
from src.core.language_loader import match_language, needs_language_fix, reply_language

for word in ("Ab", "Ka", "Na", "Ja", "Ma", "Ta", "In", "Am", "1", "2", "3", "english classes hai kya", "hindi nahi aati"):
    assert match_language(word) is None, (word, match_language(word))
for tap, lang in (("Hindi", "Hindi"), ("हिन्दी (Hindi)", "Hindi"), ("ਪੰਜਾਬੀ (Punjabi)", "Punjabi"), ("english", "English")):
    assert match_language(tap) == lang, (tap, match_language(tap))

# The exact turn from 919915220028: "Ab" after "App download ho gaya" keeps the customer in Hinglish.
s = apply_extraction_to_state({"course": "ladies_dance", "language": "Hinglish (Latin script)"},
                              {"customer_intent": "OTHER", "detected_language": "Hinglish (Latin script)", "_raw_text": "Ab"})
assert s["language"] == "Hinglish (Latin script)" and not s.get("language_selected"), s.get("language")
print("OK: short everyday words never switch the language; button taps and language names still do")

# Customer asked "talk in English", then kept typing Hinglish: replies must stay English until they ask otherwise.
s = apply_extraction_to_state({"course": "kathak", "language": "Hinglish (Latin script)"},
                              {"customer_intent": "OTHER", "explicit_language_request": "English",
                               "detected_language": "English", "_raw_text": "please talk in english"})
assert s["language"] == "English" and s["language_selected"], s.get("language")
s = apply_extraction_to_state(s, {"customer_intent": "DAY_SELECTION", "detected_language": "Hinglish (Latin script)",
                                  "_raw_text": "weekend wala batch chahiye mujhe"})
assert s["language"] == "English", s.get("language")
s = apply_extraction_to_state(s, {"customer_intent": "OTHER", "explicit_language_request": "Hinglish",
                                  "detected_language": "Hinglish (Latin script)", "_raw_text": "hinglish me baat karo"})
assert s["language"].startswith("Hinglish"), s.get("language")
print("OK: an explicitly chosen language sticks across later Hinglish messages until another is asked for")

# Real Ladies Dance chat: the customer asked for Hindi, the bot still sent Hinglish and English. Those must be caught,
# while a proper Hindi reply that keeps English course names, ₹ amounts and a link must pass untouched.
HINGLISH = "Ye achha idea hai! Aap 1 Week Pass le sakti hain, jo sirf ₹99 mein hai. Aapko aur koi sawaal hai?"
ENGLISH = "Does this answer your question, or would you like to know more? 😊"
HINDI = "बिलकुल! आपका 1 वीक पास *Ladies Bollywood Dance* के लिए तैयार है। कुल फीस ₹99 है: https://rzp.io/rzp/OKvQ9KiM"
HINDI_SHORT = "क्या आप *Ladies Bollywood Dance* के लिए UPI QR चाहेंगे? 😊"
for lang in ("Hindi", "Hindi (Devanagari script)", "Marathi (Devanagari script)"):
    assert needs_language_fix(HINGLISH, lang) and needs_language_fix(ENGLISH, lang), lang
    assert not needs_language_fix(HINDI, lang) and not needs_language_fix(HINDI_SHORT, lang), lang
for lang in ("Hinglish (Latin script)", "Hinglish", "English"):
    assert needs_language_fix(HINDI, lang), lang
    assert not needs_language_fix(HINGLISH, lang) and not needs_language_fix(ENGLISH, lang), lang
for lang in (None, "", "Spanish"):
    assert not needs_language_fix(HINGLISH, lang) and not needs_language_fix(HINDI, lang), lang
assert reply_language("Hinglish (Latin script)").startswith("Hinglish") and reply_language("English") == "English"
print("OK: replies in the wrong script are flagged for translation; correct Hindi with English names is left alone")

# Real chat: customer typed "मराठी" and was told "I can only help in Hindi". Marathi / Tamil must be answered in themselves.
from src.core.prompt import _language_enforcement
for lang in ("Marathi (Devanagari script)", "Marathi", "Tamil (Tamil script)"):
    assert reply_language(lang) == lang, (lang, reply_language(lang))
    assert f"strictly in {lang}" in _language_enforcement(lang) and "Hindi" not in _language_enforcement(lang), lang
assert reply_language("Hindi") == reply_language("Hindi (Devanagari script)") == "Hindi (Devanagari script)"
assert "strictly in Hindi (Devanagari script)" in _language_enforcement("Hindi (Devanagari script)")
assert "Latin/English alphabet" in _language_enforcement("Hinglish (Latin script)")
assert "Latin/English alphabet" in _language_enforcement("Hindi (Latin script)")  # transliterated Hindi stays Latin
# A Hindi reply (or the English Gmail ask) sent to a Marathi customer is in the wrong language: translate, don't ship it.
assert needs_language_fix(ENGLISH, "Marathi (Devanagari script)")
print("OK: Marathi, Tamil, ... are answered in their own language, never forced to Hindi")
