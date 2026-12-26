"""
coupons.py — Centralized, Dynamic Coupon and Package Configuration Registry.
Derives packages, base fees, offer prices, coupon codes, and dynamic formatting
directly from structured course knowledge bases via kb_loader.
Zero hardcoded prices or codes in Python.
"""

from typing import Optional, Dict, Any, List
import re
from src.core import kb_loader


def get_coupon_registry(course_id: str = "yoga") -> Dict[str, Dict[str, Any]]:
    """Fetches coupons dynamically from structured course JSON via kb_loader."""
    return kb_loader.get_course_coupons(course_id)


# Module-level default exports for backward compatibility
COUPON_REGISTRY: Dict[str, Dict[str, Any]] = get_coupon_registry("yoga")
VALID_PACKAGES: Dict[str, str] = kb_loader.get_valid_packages("yoga")


def detect_package_from_text(text: Optional[str], course_id: str = "yoga") -> Optional[str]:
    """
    Dynamically identifies a course package duration from user text.
    Iterates over the active course's registry from JSON, matching against:
    1. Exact canonical name
    2. Explicit coupon code
    3. JSON-defined aliases
    4. Exact base or offer prices
    5. Dynamic numeric duration patterns derived from the canonical name.
    Guards against misinterpreting class timings (e.g. '6:00 AM', '1:00 PM').
    """
    if not text:
        return None
    t = re.sub(r"\s+", " ", text.strip().lower())

    registry = get_coupon_registry(course_id) or get_coupon_registry("yoga")
    if not registry:
        return None

    # 1. Exact canonical duration match
    for canonical_name in registry.keys():
        if t == canonical_name.lower():
            return canonical_name

    # 2. Check coupon codes from registry
    for canonical_name, data in registry.items():
        code = data.get("code", "").lower()
        if code and re.search(rf"\b{re.escape(code)}\b", t):
            return canonical_name

    # 3. Check JSON-defined aliases
    for canonical_name, data in registry.items():
        for alias in data.get("aliases", []):
            if re.search(rf"\b{re.escape(alias.lower())}\b", t):
                return canonical_name

    # 4. Check prices (offer_price prioritized over base_price in short text)
    if not re.search(r"\b(?:am|pm)\b", t):
        # Check offer price first (what customers actually buy/quote)
        for canonical_name, data in registry.items():
            offer = str(data.get("offer_price", ""))
            if offer and (re.search(rf"\b{offer}\b", t) or re.search(rf"₹\s*{offer}\b", t)):
                if len(t) <= 30 or re.search(rf"₹\s*{offer}\b", t):
                    return canonical_name
        # Fallback to base price
        for canonical_name, data in registry.items():
            base = str(data.get("base_price", ""))
            if base and (re.search(rf"\b{base}\b", t) or re.search(rf"₹\s*{base}\b", t)):
                if len(t) <= 30 or re.search(rf"₹\s*{base}\b", t):
                    return canonical_name

    # 5. Dynamic numeric + duration unit match
    # Sort with longer durations first (e.g. Years / 12 Months before 1 Month) to avoid prefix collision
    def _duration_sort_key(item):
        name = item[0].lower()
        nums = re.findall(r"\d+", name)
        val = int(nums[0]) if nums else 1
        if "year" in name or "yr" in name:
            return val * 365
        elif "month" in name:
            return val * 30
        elif "week" in name:
            return val * 7
        return val

    sorted_packages = sorted(registry.items(), key=_duration_sort_key, reverse=True)

    for canonical_name, data in sorted_packages:
        name_lower = canonical_name.lower()
        nums = re.findall(r"\d+", canonical_name)
        num = nums[0] if nums else None

        if "year" in name_lower and num:
            # Matches "1 year", "1 yr", "1y", "1 saal", or "12 months", "12m"
            if re.search(rf"\b(?:{num}\s*(?:years?|year|yr|yrs|y|saal)|(?:12\s*(?:months?|month|m|mahine?)))\b", t):
                return canonical_name
            if re.match(rf"^(?:{num}y|{num}yr|{num}\s*year|12m|12)$", t):
                return canonical_name

        elif "month" in name_lower and num:
            # Guard against clock times for 1 Month (e.g. '1:00 pm', '1 pm', '10:00 am')
            if num == "1" and re.search(r"\b1(?::00)?\s*(?:pm|am)\b", t):
                continue
            if re.search(rf"\b(?:{num}\s*(?:months?|month|m|mo|mahina|mahine)|(?:months?|month|m|mo)\s*{num})\b", t):
                return canonical_name
            if re.match(rf"^(?:{num}m|m{num}|{num}mo|mo{num}|{num}\s*months?|months?\s*{num})$", t):
                return canonical_name

        elif "week" in name_lower and num:
            if re.search(rf"\b{num}\s*(?:weeks?|week|w|hafta|hafte)\b", t):
                return canonical_name

        elif "day" in name_lower and num:
            if re.search(rf"\b{num}\s*(?:days?|day|d|din)\b", t):
                return canonical_name

    return None


def detect_unoffered_duration(text: Optional[str], course_id: str = "yoga", allowed_packages: Optional[list] = None) -> Optional[str]:
    """
    Detects if the user requested a specific package duration that is NOT offered in our catalog
    (e.g. '2 years', '2 yearly', '5 years', '2 months', '15 days', '6 weeks').
    Returns the normalized unoffered duration string (e.g. '2 Years', '2 Months') or None.
    """
    if not text:
        return None
    pkgs = allowed_packages or list(get_coupon_registry(course_id).keys())
    m = re.search(
        r"\b(?:(\d+)\s+)?(\d+)\s*(years?|yearly|yr|yrs|y|saal|months?|mahina|mahine|weeks?|hafte|hafta|w|days?|din|d)\b",
        text,
        re.IGNORECASE,
    )
    if m:
        num = int(m.group(2))
        unit = m.group(3).lower()
        if any(unit.startswith(x) for x in ["y", "saal"]):
            u_norm = "Year" if num == 1 else "Years"
        elif any(unit.startswith(x) for x in ["month", "mah"]):
            u_norm = "Month" if num == 1 else "Months"
        elif any(unit.startswith(x) for x in ["w", "haf"]):
            u_norm = "Week" if num == 1 else "Weeks"
        elif any(unit.startswith(x) for x in ["d", "din"]):
            u_norm = "Day" if num == 1 else "Days"
        else:
            return None
        cand = f"{num} {u_norm}"
        if cand not in pkgs:
            return cand
    return None


def normalize_package_name(text: Optional[str], course_id: str = "yoga") -> Optional[str]:
    """Finds the matching canonical package name from any string, alias, or sentence."""
    if not text:
        return None
    t = text.strip()
    registry = get_coupon_registry(course_id)
    for canonical_name in registry.keys():
        if t.lower() == canonical_name.lower():
            return canonical_name
    return detect_package_from_text(t, course_id=course_id)


def get_coupon_details(package_name: Optional[str], course_id: str = "yoga") -> Optional[Dict[str, Any]]:
    if not package_name:
        return None
    registry = get_coupon_registry(course_id)
    canonical = normalize_package_name(package_name, course_id=course_id)
    if canonical and canonical in registry:
        return registry[canonical]
    return None


def get_all_coupon_codes(course_id: str = "yoga") -> List[str]:
    registry = get_coupon_registry(course_id)
    return [data["code"] for data in registry.values() if data.get("code")]


def get_coupon_code_for_package(package_name: Optional[str], course_id: str = "yoga") -> Optional[str]:
    details = get_coupon_details(package_name, course_id=course_id)
    return details["code"] if details else None


def format_coupon_prompt_string(package_name: Optional[str], course_id: str = "yoga") -> str:
    registry = get_coupon_registry(course_id)
    all_codes_summary = ", ".join(
        f"{pkg}: *{data['code']}* (Offer: {data['currency']}{data['offer_price']:,})"
        for pkg, data in registry.items()
    )
    details = get_coupon_details(package_name, course_id=course_id)
    if details:
        canonical = normalize_package_name(package_name, course_id=course_id)
        return (
            f"Active Selected Package: {canonical} -> Code *{details['code']}* (Offer Price: {details['currency']}{details['offer_price']:,}).\n"
            f"   (ALL {course_id.title()} Package Coupon Codes: {all_codes_summary}.\n"
            f"   RULE: If customer asks about or chooses any different package duration, ALWAYS give the exact coupon code and offer price corresponding to that package!)"
        )
    return all_codes_summary


def format_coupon_banner(
    package_name: Optional[str],
    language: str = "hinglish",
    is_frustrated: bool = False,
    course_id: str = "yoga"
) -> str:
    details = get_coupon_details(package_name, course_id=course_id)
    canonical = normalize_package_name(package_name, course_id=course_id)
    registry = get_coupon_registry(course_id)

    if details:
        code = details["code"]
        code_details_hi = f"✨ Coupon Code: *{code}* ({canonical} package ke liye)"
        code_details_en = f"✨ Coupon Code: *{code}* (for {canonical} package)"
    else:
        lines = [f"• {pkg} duration: *{data['code']}*" for pkg, data in registry.items()]
        code_details_hi = "\n".join(lines)
        code_details_en = code_details_hi

    course_title = course_id.title()
    if is_frustrated:
        return (
            f"Bilkul denge! Hum daily live {course_title} classes conduct karte hain 😊\n\n"
            "Ye raha aapka special welcome discount coupon code 🎁\n\n"
            f"{code_details_hi}\n\n"
            "Isko Sensationz App ya website checkout par enter karke apply karein. Class mein milte hain! ✨"
        )
    elif any(k in str(language).lower() for k in ["hindi", "hinglish"]):
        return (
            "🎉 Sensationz family mein aapka swagat hai! 🌸\n"
            "Aapka welcome discount coupon code ye raha 🎁\n\n"
            f"{code_details_hi}\n\n"
            "Isko Sensationz App ya website checkout par enter karke apply karein aur offer price activate karein. Class mein milte hain! ✨"
        )
    else:
        return (
            "🎉 Welcome to the Sensationz family! 🌸\n"
            "Here is your welcome discount coupon code 🎁\n\n"
            f"{code_details_en}\n\n"
            "Please enter this code during checkout in the Sensationz App or website to activate your discount. See you in class! ✨"
        )


def build_coupon_context(state: Optional[Dict[str, Any]] = None, course_id: str = "yoga") -> str:
    """
    Builds coupon and discount policy context for the LLM.
    Unrestricted policy: ALWAYS provide base price, offer price, and corresponding coupon code.
    """
    course_kb = kb_loader.get_course_data(course_id)
    packages = course_kb.get("pricing", {}).get("packages", [])

    if packages and not get_all_coupon_codes(course_id):
        return "\n".join([
            "• DISCOUNT POLICY: THIS COURSE HAS NO COUPON CODES.",
            "  - The offer price applies directly. NEVER mention, promise or invent a coupon code, and never ask the customer to apply one.",
            "  - If the customer asks for a code, say no code is needed: the offer price is already applied to their payment in this chat.",
            "  - OFFICIAL PACKAGES:",
        ] + [f"  • {p.get('duration')}: Regular ₹{p.get('base_price')}, Offer Price ₹{p.get('offer_price')}" for p in packages])

    lines = [
        "• DISCOUNT & COUPON POLICY (UNRESTRICTED — SEND ALONG WITH PRICES):",
        "  - Coupon codes are completely open and unrestricted.",
        "  - Whenever quoting, listing, or discussing package fees or prices, ALWAYS provide the base price, the offer price, and the corresponding coupon code for each package.",
        "  - Instruct customers to apply the coupon code at checkout on the Sensationz App or website.",
        "  - OFFICIAL PACKAGES & COUPONS (Source of truth — use ONLY exact codes below, NEVER fabricate):"
    ]
    for pkg in packages:
        coupon = pkg.get("coupon_code")
        coupon_str = f" | Coupon: *{coupon}*" if coupon else ""
        lines.append(f"  • {pkg.get('duration')}: Regular ₹{pkg.get('base_price')}, Offer Price ₹{pkg.get('offer_price')}{coupon_str}")
    return "\n".join(lines)


def format_coupon_unlock_delivery(
    package_name: Optional[str] = None,
    course_id: str = "yoga",
    language: str = "hinglish"
) -> str:
    """
    Returns the clean coupon code delivery block to replace [UNLOCK_COUPON]
    when intercepted by the backend.
    """
    if not get_all_coupon_codes(course_id):
        return ""
    details = get_coupon_details(package_name, course_id=course_id)
    canonical = normalize_package_name(package_name, course_id=course_id)
    registry = get_coupon_registry(course_id)

    if details:
        code = details["code"]
        offer = details["offer_price"]
        if any(k in str(language).lower() for k in ["hindi", "hinglish"]):
            return (
                f"\n\nYe raha aapka Welcome Offer coupon code 🎁🪔\n"
                f"✨ Coupon Code: *{code}* ({canonical} package ke liye — Offer Price: ₹{offer})\n\n"
                "Isko Sensationz App ya website checkout par enter karke apply karein. Class mein milte hain! ✨"
            )
        else:
            return (
                f"\n\nHere is your Welcome Offer coupon code 🎁🪔\n"
                f"✨ Coupon Code: *{code}* (for {canonical} package — Offer Price: ₹{offer})\n\n"
                "Please enter this code during checkout in the Sensationz App or website to activate your discount. See you in class! ✨"
            )
    else:
        lines = [f"• {pkg}: *{data['code']}* (Offer: ₹{data['offer_price']})" for pkg, data in registry.items()]
        codes_block = "\n".join(lines)
        if any(k in str(language).lower() for k in ["hindi", "hinglish"]):
            return (
                f"\n\nYe rahe aapke Welcome Offer coupon codes 🎁🪔\n"
                f"{codes_block}\n\n"
                "Apne selected package ke liye coupon code Sensationz App ya website checkout par enter karke apply karein. Class mein milte hain! ✨"
            )
        else:
            return (
                f"\n\nHere are your Welcome Offer coupon codes 🎁🪔\n"
                f"{codes_block}\n\n"
                "Please enter the coupon code for your selected package during checkout in the Sensationz App or website. See you in class! ✨"
            )
