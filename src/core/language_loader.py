"""
language_loader.py — Centralized Language Configuration & Matching Loader.

Loads data/languages.json to dynamically provide:
- Supported languages, display names, and button labels
- First-turn language selection prompt and buttons
- Robust alias matching for incoming user text or button clicks
"""

import os
import re
import json
from typing import Dict, Any, List, Optional

_BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_LANGUAGES_FILE = os.path.join(_BASE_DIR, "data", "languages.json")

_LANG_CACHE: Optional[Dict[str, Any]] = None


def clear_cache() -> None:
    """Clears language cache (useful during testing or hot reloading)."""
    global _LANG_CACHE
    _LANG_CACHE = None


def get_language_config() -> Dict[str, Any]:
    """Loads and caches configuration from data/languages.json."""
    global _LANG_CACHE
    if _LANG_CACHE is not None:
        return _LANG_CACHE

    if os.path.exists(_LANGUAGES_FILE):
        try:
            with open(_LANGUAGES_FILE, "r", encoding="utf-8") as f:
                _LANG_CACHE = json.load(f)
                return _LANG_CACHE
        except Exception as e:
            print(f"[language_loader] Error loading {_LANGUAGES_FILE}: {e}")

    _LANG_CACHE = {
        "default_language": "English",
        "prompt_message": "Welcome to Sensationz! 🙏\n\nPlease select your preferred language:\nकृपया अपनी पसंदीदा भाषा चुनें:",
        "languages": [
            {
                "id": "english",
                "name": "English",
                "button_label": "English",
                "aliases": ["english", "eng"]
            },
            {
                "id": "hindi",
                "name": "Hindi",
                "button_label": "हिन्दी (Hindi)",
                "aliases": ["hindi", "हिन्दी", "हिंदी"]
            }
        ]
    }
    return _LANG_CACHE


def get_default_language() -> str:
    """Returns the default language name configured in data/languages.json."""
    cfg = get_language_config()
    return cfg.get("default_language", "English")


def get_language_prompt() -> Dict[str, Any]:
    """Returns the initial language selection prompt message and quick-reply buttons."""
    cfg = get_language_config()
    prompt = cfg.get("prompt_message", "Welcome to Sensationz! 🙏\nPlease select your preferred language:")
    configured_buttons = cfg.get("prompt_buttons")
    if configured_buttons:
        buttons = configured_buttons
    else:
        buttons = [lang.get("button_label", lang.get("name")) for lang in cfg.get("languages", [])][:3]
    return {
        "message": prompt,
        "buttons": buttons
    }


def match_language(text: str) -> Optional[str]:
    """
    Matches user input or button text against configured languages and aliases.
    Returns the canonical language name (e.g. 'English', 'Hindi', 'Hinglish') or None.
    """
    if not text:
        return None

    cleaned = text.strip().lower()
    # Guard against common conversational greetings being mistaken for language selections
    if cleaned in {"hi", "hello", "hey", "hii", "hiii", "helo", "hola", "namaste", "namaskar", "pranam"}:
        return None

    cfg = get_language_config()

    for lang in cfg.get("languages", []):
        name = lang.get("name", "").lower()
        lid = lang.get("id", "").lower()
        btn = lang.get("button_label", "").lower()
        aliases = [a.lower() for a in lang.get("aliases", [])]

        # Exact only (a button tap or the bare language name). Partial matching turned everyday words into a
        # locked language ("Ab" -> Punjabi, "Na" -> Kannada); requests like "Hindi mein baat karo" come from the
        # classifier's explicit_language_request, which reads meaning in any language.
        if cleaned in [name, lid, btn] or cleaned in aliases:
            return lang.get("name")

    return None


_LATIN_LANG_MARKERS = ("english", "hinglish", "latin", "roman")
_NATIVE_LANG_MARKERS = (
    "devanagari", "hindi", "marathi", "tamil", "telugu", "kannada", "malayalam",
    "bengali", "gujarati", "punjabi", "odia", "urdu", "arabic",
)


def reply_language(language: Optional[str]) -> Optional[str]:
    """The language + script replies must be written in, or None when unknown.
    Only Hindi is answered in Hindi; every other language (Marathi, Tamil, ...) is answered in itself, as in prompt._language_enforcement."""
    lang = str(language or "").strip()
    low = lang.lower()
    if not low:
        return None
    if "hinglish" in low:
        return "Hinglish (Hindi written in the Latin/English alphabet)"
    if any(m in low for m in _LATIN_LANG_MARKERS):
        return lang
    if "hindi" in low:
        return "Hindi (Devanagari script)"
    return lang


def needs_language_fix(text: Optional[str], language: Optional[str]) -> bool:
    """True when text is mostly in the wrong script for the customer: Latin/English letters to a Hindi, Tamil, ...
    customer, or a native script to an English / Hinglish one. Links, emails, numbers, ₹ and emojis don't count.
    Unknown or other Latin languages (Spanish, ...) are never flagged."""
    low = str(language or "").lower()
    latin_target = any(m in low for m in _LATIN_LANG_MARKERS)
    native_target = not latin_target and any(m in low for m in _NATIVE_LANG_MARKERS)
    if not text or not (latin_target or native_target):
        return False
    native = latin = 0
    for word in re.sub(r"https?://\S+|www\.\S+|\S+@\S+", " ", text).split():
        if any(c.isalpha() and ord(c) >= 0x0590 for c in word):
            native += 1
        elif re.search(r"[A-Za-z]", word):
            latin += 1
    wrong, right = (native, latin) if latin_target else (latin, native)
    # ponytail: word-count heuristic. English course/teacher names inside a Hindi reply are tolerated up to 2:1;
    # Hinglish sent to an English customer is not caught (same script) and would need a word-list check.
    return wrong >= 3 and wrong > 2 * right


def get_agent_button(language: Optional[str] = None) -> str:
    """
    Returns the 'Talk to Agent' button label for the specified language.
    Strict rule:
    - Hindi -> 'एजेंट से बात'
    - Hinglish -> 'Agent se baat'
    - For users other than Hindi and Hinglish, always use English: 'Talk to Agent'
    """
    if not language:
        return "Talk to Agent"

    lang_lower = str(language).lower().strip()
    cfg = get_language_config()

    for lang in cfg.get("languages", []):
        lid = lang.get("id", "").lower()
        lname = lang.get("name", "").lower()
        if (lid in lang_lower or lname in lang_lower) and lid in ("hindi", "hinglish"):
            return lang.get("agent_button", "Talk to Agent")

    return "Talk to Agent"


def get_all_agent_buttons() -> set:
    """Returns a set of all recognized agent button labels in lowercase."""
    cfg = get_language_config()
    labels = {"talk to agent", "agent"}
    for lang in cfg.get("languages", []):
        btn = lang.get("agent_button")
        if btn:
            labels.add(btn.strip().lower())
    return labels
