"""Self-check: "app me kam hai, tum zyada maang rahe ho" / "my friend paid 500" / "last price?" gets ONE fixed reply (no information,
maybe for existing clients only, all support numbers) on WhatsApp, Instagram and Facebook, and never stops the AI or its
follow-ups. Asked again within the hour, or when the price is our own listed one (the gap is GST), the AI answers instead.
Refund demands, opt-outs, payment claims, requests for a person and paid students keep their own path.
Whether a message IS about another price is the model's call. Offline here: fake models, sender, state.
Run: python scripts/check_other_price.py
"""
import asyncio
import json
import os
import sys
import time
from types import SimpleNamespace

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

# Before any src import: .env points at the live services. load_dotenv never overrides what is already set.
for _key in ("SUPABASE_URL", "SUPABASE_KEY", "REDIS_URL", "UPSTASH_REDIS_REST_URL", "UPSTASH_REDIS_REST_TOKEN",
             "OPENROUTER_API_KEY"):
    os.environ[_key] = ""
os.environ["OPENAI_API_KEY"] = "offline-check"

from src.api import routes
from src.core import conversation_handler as ch, intent_classifier as ic, kb_loader
from src.core.pricing_engine import calculate_exact_fee, get_valid_packages, is_listed_price
from src.workers import tasks

NUMBERS = [e["phone"] for e in kb_loader.get_support_executives()]
KATHAK = {"course": "kathak", "language": "Hinglish (Latin script)", "dm_engaged": True}
BILL = calculate_exact_fee("kathak", "1 Month")  # read from the course file, so a price change does not break this check
OTHER = BILL["offer_price"] - 1                  # a price we do not list
assert len(NUMBERS) == 4, NUMBERS

# ── 1. "Our own price": every listed amount of every course, however the model writes it, and nothing else ──
for course in ("kathak", "yoga", "face_yoga", "ladies_dance", "fitness"):
    for duration in get_valid_packages(course):
        bill = calculate_exact_fee(course, duration)
        for key in ("base_price", "offer_price", "gst_amount", "final_payable_amount"):
            assert is_listed_price(bill[key], course, duration) and is_listed_price(bill[key], course), (course, duration, key)
assert is_listed_price(f"₹{BILL['base_price']:,}", "kathak") and is_listed_price(float(BILL["offer_price"]), "kathak")
assert is_listed_price(BILL["offer_price"], None), "no course chosen yet: a price from our ads is still ours"
assert not is_listed_price(BILL["offer_price"], "kathak", "3 Months"), "the 1 Month price is not a 3 Months price"
assert not any(is_listed_price(v, "kathak") for v in (None, "", 0, OTHER))
print("OK 1: listed prices recognised per course and package")


# ── 2. The classifier's answer becomes a price question: not a refusal, a package choice or spam ──
def extract(answer, state=KATHAK, text="app me 3 month ka itna kam dikha raha hai"):
    class Model:
        async def ainvoke(self, messages):
            return SimpleNamespace(content=json.dumps({"customer_intent": "QUESTION", "wants_other_price": True, **answer}))
    ic._get_classifier_llm = lambda: Model()
    return asyncio.run(REAL_EXTRACT(text, dict(state), []))


REAL_EXTRACT = ic.extract_intent_and_state_changes  # part 3 swaps in a fake
flags = extract({"other_price_amount": OTHER, "customer_intent": "DISINTEREST", "is_disinterested": True,
                 "selected_package": "3 Months", "spam_signal": "spam"})
assert flags["wants_other_price"] and not flags["other_price_is_listed"], flags
assert (flags["customer_intent"], flags["is_disinterested"], flags["selected_package"], flags["spam_signal"]) == ("QUESTION", False, None, "none"), flags
assert extract({"other_price_amount": calculate_exact_fee("kathak", "3 Months")["offer_price"]})["other_price_is_listed"], "our own price: the gap is GST"
for own_path in ({"is_complaint_or_refund": True}, {"wants_stop_messaging": True}, {"claims_payment_or_enrollment": True},
                 {"requests_human_agent": True}, {"customer_intent": "AGENT_REQUEST"}):
    got = extract(own_path, text="app me kam hai")
    assert not got["wants_other_price"] and all(got[k] == v for k, v in own_path.items()), (own_path, got)
    assert not extract(own_path)["wants_other_price"], (own_path, "naming a duration as well")
assert not extract({}, {**KATHAK, "payment_status": "PAID", "stage": "ENROLLED"})["wants_other_price"], "a paid student keeps the paid prompt"
for prompt in (ic.EXTRACTOR_SYSTEM_PROMPT, ic.EXTRACTOR_SYSTEM_PROMPT_COMPACT):  # PROMPT_OPTIMIZATION_V2 picks one of them
    assert '"wants_other_price": boolean' in prompt and '"other_price_amount": number' in prompt
print("OK 2: a price question, unless it is a refund demand, opt-out, payment claim, agent request or paid student")

# ── 3. The whole turn ─────────────────────────────────────────────────────────────────────────────
SENT, STORE, PROMPTS, HANDOFFS, FLAGS = [], {}, [], [], {}


async def fake_flags(text, state=None, history=None):
    return {**ic._empty_flags(), "detected_language": (state or {}).get("language"), **FLAGS}


async def fake_send(phone, text, *a, **k):
    SENT.append(text)
    return True


async def fake_get(phone):
    return dict(STORE[phone])


async def fake_save(phone, state):
    STORE[phone] = dict(state)


async def fake_none(*a, **k):
    return None


async def fake_same(text, language):
    return text


async def fake_handoff(phone, *a, **k):
    HANDOFFS.append(phone)
    return True


async def no_refusal_engine(*a, **k):
    raise AssertionError("a price question must never reach the refusal engine: it can hand the chat to an agent")


def never(*a, **k):
    raise AssertionError("a price question must never switch the AI off")


class ReplyModel:
    async def ainvoke(self, messages):
        PROMPTS.append(messages[0].content)
        return SimpleNamespace(content='{"reply": "AI reply", "followup": null}')


ic.extract_intent_and_state_changes = fake_flags
ch._get_reply_llm = lambda: ReplyModel()
ch.get_user_state_async, ch.save_user_state_async, ch.send_text_message_async = fake_get, fake_save, fake_send
ch.save_message_async = ch.log_message_async = fake_none
ch._in_customer_language, ch.execute_agent_handoff_async, ch.evaluate_refusal_async = fake_same, fake_handoff, no_refusal_engine
ch.mark_escalated = ch.kill_ai = never


def turn(phone, text="app me kam hai", state=None, **flags):
    if state is not None:
        STORE[phone] = {"phone": phone, **state}
    FLAGS.clear()
    FLAGS.update(flags)
    SENT.clear(), PROMPTS.clear(), HANDOFFS.clear()
    result = asyncio.run(ch._handle_conversation_turn_unlocked(phone, text, history=[]))
    return result["status"], STORE[phone]


def alive(state):
    return not HANDOFFS and not state.get("is_escalated") and (state.get("next_followup_due_at") or 0) > time.time() and not state.get("refusal_stage")


ASK = {"wants_other_price": True}
for phone, language, text, words in (
        ("919999000444", "Hinglish (Latin script)", "app me kam hai", "existing clients ke liye valid"),
        ("ig_17841400000000001", "English", "your app shows less", "valid only for our existing clients"),
        ("fb_1234567890123456", "Hindi (Devanagari script)", "ऐप में कम है", "मौजूदा क्लाइंट्स")):
    lead = {**KATHAK, "language": language, "refusal_stage": 2, "package": "1 Month", "stage": "PACKAGE_SELECTED"}
    status, state = turn(phone, text, lead, **ASK)
    assert status == "other_price" and len(SENT) == 1 and not PROMPTS, (phone, status, SENT)
    assert words in SENT[0] and all(n in SENT[0] for n in NUMBERS), SENT
    assert alive(state) and state["package"] == "1 Month", (phone, state)

    state["refusal_stage"] = 2
    status, state = turn(phone, text, state, **ASK)  # again within the hour
    assert status == "answered" and SENT == ["AI reply"] and "OTHER PRICE, asked again" in PROMPTS[0] and alive(state), (phone, status, SENT)

    status, state = turn(phone, text, {**state, "other_price_sent_at": time.time() - ch.OTHER_PRICE_COOLDOWN_SEC - 1}, **ASK)
    assert status == "other_price" and alive(state), "after the cooldown it goes out again"

status, state = turn("919999000555", "app me 700 hai, 826 kyu?", state={**KATHAK, "refusal_stage": 2}, other_price_is_listed=True, **ASK)
assert status == "answered" and SENT == ["AI reply"] and "PRICE GAP" in PROMPTS[0] and alive(state), (status, SENT)
assert not state.get("other_price_sent_at"), "explaining our own GST must not use up the fixed reply"
status, state = turn("919999000666", state={**KATHAK, "payment_claimed": True}, **ASK)
assert status == "other_price" and not state.get("next_followup_due_at"), "said they paid: still no sales follow-ups"
status, state = turn("ig_17841400000000002", "extra discount chahiye 9876543210", state=KATHAK, **ASK)
assert status == "answered" and state["contact_phone"] == "919876543210", "they answered our own 'extra discounts?' reminder"
turn("919999000777", "kathak ki fees?", state=KATHAK)
assert "OTHER PRICE" not in PROMPTS[0] and "PRICE GAP" not in PROMPTS[0]
print("OK 3: fixed reply once an hour on every channel; AI on, follow-ups armed, no handoff, package kept")

# ── 4. After our reply people write "support": that alone must not hand the chat to an agent ──
for words in (tasks.AGENT_TRIGGER_WORDS, routes.AGENT_TRIGGER_WORDS):
    assert not tasks.matches_any("ok main support team ko call karti hu", words) and tasks.matches_any("agent chahiye", words)
assert turn("919999000888", "support", state=KATHAK)[0] == "handed_off" and HANDOFFS, "'support' on its own still asks for a person"
print("OK 4: mentioning support keeps the AI on; asking for it still works")
