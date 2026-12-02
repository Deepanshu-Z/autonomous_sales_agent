"""Self-check: a 1-on-1 / personal class request gets the Customer Support numbers and stops the bot + follow-ups,
and ONLY the customer's own typed words can trigger that. No OpenAI / WhatsApp calls.
Run: python scripts/check_one_on_one.py
"""
import asyncio
import json
import os
import sys
from itertools import product
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from src.core import conversation_handler as ch, intent_classifier as ic
from src.core.kb_loader import format_support_executives_display

is_1on1 = ic.is_one_on_one_request


def check(label, cases, expected):
    wrong = [c for c in cases if is_1on1(c) is not expected]
    assert not wrong, f"{label}: {len(wrong)}/{len(cases)} wrong, e.g. {wrong[:5]}"
    return len(cases)


# ── 1. Real customer messages (from chat history) ─────────────────────────────
REAL_YES = [
    "Can I get 1-on-1 private classes at home?", "I want one to one learn yoga", "Personal yoga chahiye",
    "Personal class ka kya charge hai", "One to one", "Personal coach", "I need online one to one class",
    "Ap personal classes dete h dance ki?", "Hum ko shadi ke liye. Personal dance shikhna hai",
    "Do you also have 1-1 sessions?", "Mujhe 1-1 chahiye", "Fees per month plus one to one class",
    "I want individual class", "Looking personal dance session", "1:1 me hoga", "Also will it be one to 1",
    "I need 1-1 batch or 2-3people batch", "Also do you provide private online classes",
    "Kya Isme individual session hote h ?", "One on one class h kya", "u hv one to one",
    "One on one or max 2-3 people in a batch so she actually learns something",
    "Is there any solo batch where one to one", "Yes is there any 1-1 classes also", "Its not one to one class?",
]
REAL_NO = [
    # every one of these got the 1-on-1 reply in production and switched the bot off
    "Yes", "And Thursday", "need demo class", "Can i take a demo class", "Demo trial class one session please",
    "1-2 din k Free demo class de phele", "Sorry I want  1 trail class", "U choose good instructre for me",
    "You decide since I don't know them",
    "What will be songs if it’s suitable for me so definitely I will pay otherwise I will choose personal choreographer",
    # look-alikes
    "Sbka 1-1 bhejo", "Mujhe 1 to 1 nahi. I'm asking about 1 free trial class.", "1 one month ka kitana hai fees",
    "11-12", "11 to 12", "12 to 1 pm aur 1 to 2 pm wala time mere liye sabse suitable hain",
    "Forst time 1 one thik rahega ji", "Jo bohot aram se ek ek kar ke bataye",
    "Whether your yoga course contain personalized diet plan", "I couldn't pick up call due to same personal reason",
    "Firstly I want to talk personally and clear my doubts", "Do u pay personal attention as it’s online?",
    "I need English speaking tutor", "How many person there in 1 batch or is just individual person in 1 batch",
    # "group or 1-on-1?" stays with the bot
    "Is it one on one or group class", "it will grouo or 1:1 session", "Its 1-1 class or group?",
    "Group or individual class", "Morning available? It is One-to-one classes or group",
]
n_real = check("real yes", REAL_YES, True) + check("real no", REAL_NO, False)

# ── 2. Generated combinations ────────────────────────────────────────────────
ONES = ["1", "one", "One", "ONE"]
SEPS = ["-", " - ", ":", " : ", " on ", "-on-", " to ", "-to-", " On ", " TO "]
FRAMES = ["{}", "{} class", "is it {}?", "mujhe {} chahiye", "I want {} sessions please", "{} h kya",
          "Fees for {}?", "hi\n{} milega?"]
yes = [f.format(a + s + b) for a, s, b, f in product(ONES, SEPS, ONES, FRAMES)]
yes += ["1on1", "1to1 class", "one2one", "one one class", "वन टू वन क्लास", "पर्सनल क्लास चाहिए",
        "private tuition available hai?", "mujhe sirf mere liye alag personal class chahiye",
        "no group, only 1-1", "not group, I want one to one"]
yes += [f"{w} {n}" for w, n in product(["personal", "private", "individual"],
                                      ["class", "classes", "session", "coach", "trainer", "teacher", "tuition"])]
yes += ['[Replying to: "Kaunsa batch?"]\n1-1 chahiye']

no = [f"{pre}{a}{s}{b}{post}" for a, b, s, pre, post in product(
          range(1, 13), range(1, 13), ["-", " to ", " - "], ["", "batch "], ["", " pm"]) if (a, b) != (1, 1)]
no += [p + u for p, u in product(["1-1", "1 to 1", "one-one"],
                                 [" ghanta", " hour", " baje", " month", " din", " week", " video bhejo", " am", " pm"])]
no += ["1-1.30", "1-1-2026", "121", "10:1", "price 1100", "anyone to one side"]
no += [f.format(p) for f, p in product(["group or {}", "{} or group?", "group class hai ya {}"],
                                       ["1-1", "one to one", "1 on 1", "individual class"])]
no += [f.format(p) for f, p in product(["I don't want {}", "not interested in {}", "no need of {}",
                                        "I do not need a {} class"], ["1-1", "one to one", "private"])
       if not (p == "private" and "{} class" not in f)]
no += [f'[Replying to: "1-on-1 (personal) sessions ke liye team help karegi"]\n{x}'
       for x in ["ok", "yes", "thanks", "And Thursday"]]
no += ['hi\n[Replying to: "1-on-1 sessions"]\nok', "", "   "]
n_combo = check("combos yes", yes, True) + check("combos no", no, False)
print(f"OK 1-2: {n_real} real messages and {n_combo} combinations read correctly")


# ── 3. The model's guess is ignored, including when the AI call fails ─────────
class FakeExtractor:
    async def ainvoke(self, messages):
        return SimpleNamespace(content=json.dumps(  # what the model really returned for "Yes"
            {"wants_one_on_one": True, "customer_intent": "ONE_ON_ONE_REQUEST", "detected_language": "English"}))


class DeadExtractor:
    async def ainvoke(self, messages):
        raise RuntimeError("AI down")


real_factory = ic._get_classifier_llm
for llm in (FakeExtractor(), DeadExtractor()):
    ic._get_classifier_llm = lambda: llm
    for text, want in (("Yes", False), ("And Thursday", False), ("1-1 class milegi?", True)):
        got = asyncio.run(ic.extract_intent_and_state_changes(text, {"course": "kathak"}, []))["wants_one_on_one"]
        assert got is want, (type(llm).__name__, text, got)
ic._get_classifier_llm = real_factory
for prompt in (ic.EXTRACTOR_SYSTEM_PROMPT, ic.EXTRACTOR_SYSTEM_PROMPT_COMPACT):
    assert "one_on_one" not in prompt.lower(), "the model must not be asked about 1-on-1"
print("OK 3: only the typed words decide, also when the AI call fails")


# ── 4. Handler wiring: support numbers, reply AI skipped, bot + follow-ups stopped ──
STATE = {"phone": "919999000333", "course": "kathak", "language": "Hinglish (Latin script)"}


async def fake_classifier(text, state=None, history=None):
    return {**ic._empty_flags(), "detected_language": state["language"], "wants_one_on_one": is_1on1(text)}


class NoLLM:
    async def ainvoke(self, messages):
        raise AssertionError("reply LLM must be skipped for a 1-on-1 request")


ic.extract_intent_and_state_changes = fake_classifier
ch._get_reply_llm = lambda: NoLLM()

numbers = format_support_executives_display()
for lang, word in (("Hinglish (Latin script)", "hamari"), ("English", "our")):
    out = asyncio.run(ch.handle_incoming_message("1-on-1 class milegi?", {**STATE, "language": lang}, []))
    st = out["new_state"]
    assert numbers in out["reply"] and word in out["reply"], (lang, out["reply"])
    assert st["is_escalated"] is True and st["next_followup_due_at"] is None, st
    assert st["_last_turn"]["wants_one_on_one"] is True  # the turn handler stops the bot on this flag
print("OK 4: support numbers sent, reply LLM skipped, bot + follow-ups stopped")
