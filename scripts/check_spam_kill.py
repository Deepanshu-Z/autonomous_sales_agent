"""Self-check: unified spam / noise state rules (WhatsApp, Instagram, Facebook) with no Telegram.
- Paid / QR-sent leads are never killed.
- course / team / HR resets both ignored_streak and spam_streak and sets dm_engaged = True.
- greeting leaves both streaks unchanged (blocks hi/spam alternation, never punishes a hello).
- ad_click skips the LLM without setting dm_engaged.
- explicit "spam" while not dm_engaged kills at SPAM_KILL_AFTER (2); 1 ignore + 1 spam does NOT kill.
- noise / emoji / post-engage "spam" kills at SPAM_STREAK_KILL (5).
- media-only (voice notes / photos / screenshots) is never killed.
- WhatsApp free pre-gate drops a stranger's emoji-only messages (+1 strike, kills at 5) without touching text messages.
- stays_silent, the one rule for not answering: clear spam, or an unclear message from a stranger. Never paid / QR-sent leads.
Run: python scripts/check_spam_kill.py
"""
import asyncio
import os
import sys
import time

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

for _key in ("SUPABASE_URL", "SUPABASE_KEY", "REDIS_URL", "UPSTASH_REDIS_REST_URL", "UPSTASH_REDIS_REST_TOKEN",
             "OPENROUTER_API_KEY"):
    os.environ[_key] = ""
os.environ["OPENAI_API_KEY"] = "offline-check"

from src.state import chat_state as cs
from src.workers import tasks
import src.core.meta_loader as meta_loader

KILLED, REPLIES, SAVED = [], [], []
VERDICT = [None]


async def fake_intent(text, history, state, has_course, ad_click=False):
    return VERDICT[0], "English"


async def fake_save(phone, state):
    SAVED.append(phone)


async def fake_reply(*a, **kw):
    REPLIES.append(a)


async def fake_handoff(*a, **kw):
    return True


async def no_note(phone):
    return {}


tasks._meta_dm_intent = fake_intent
tasks.save_user_state_async = fake_save
tasks.handle_ai_reply_async = fake_reply
tasks.execute_agent_handoff_async = fake_handoff
tasks.kill_ai = lambda phone, by, agent=None: KILLED.append((phone, by))
meta_loader.get_commenter_note_async = no_note


async def send(phone, state, intents):
    out = None
    for intent in intents:
        VERDICT[0] = intent
        out = await tasks._meta_gate(phone, "msg", [], state, False, time.time(), {})
    return out


async def main():
    # 1. unengaged explicit spam: silent on #1 (no kill), killed on #2
    KILLED.clear()
    state = {}
    out1 = await send("ig_1", state, ["spam"])
    assert not KILLED and out1[0] == "IGNORED" and not REPLIES and state["spam_streak"] == 1, (KILLED, out1, state)
    out2 = await send("ig_1", state, ["spam"])
    assert KILLED == [("ig_1", "auto: spam")] and out2[0] == "IGNORED", (KILLED, out2)

    # 1b. 1 ignore + 1 spam must NOT trigger spam kill (separate spam_streak)
    KILLED.clear()
    state = {}
    await send("ig_1b", state, ["ignore", "spam"])
    assert not KILLED and state["spam_streak"] == 1 and state["ignored_streak"] == 2, (KILLED, state)
    await send("ig_1b", state, ["ignore"])  # resets spam_streak back to 0
    assert not KILLED and state["spam_streak"] == 0 and state["ignored_streak"] == 3, (KILLED, state)

    # 2. noise: 4 in a row is not enough, the 5th switches it off
    KILLED.clear()
    state = {}
    await send("ig_2", state, ["ignore"] * 4)
    assert not KILLED and state["ignored_streak"] == 4, (KILLED, state)
    await send("ig_2", state, ["ignore"])
    assert KILLED == [("ig_2", "auto: spam")], KILLED

    # 3. course / team / HR reset both streaks; greeting leaves streaks unchanged
    for reset in ("course", "team", "hr"):
        KILLED.clear()
        state = {}
        await send("ig_3", state, ["ignore"] * 4 + [reset] + ["ignore"] * 4)
        assert not KILLED and state["spam_streak"] == 0 and state["dm_engaged"], (reset, KILLED, state)

    KILLED.clear()
    state = {}
    await send("ig_3g", state, ["ignore"] * 4 + ["greeting"])
    assert not KILLED and state["ignored_streak"] == 4, ("greeting must not reset or add", KILLED, state)
    await send("ig_3g", state, ["ignore"])
    assert KILLED == [("ig_3g", "auto: spam")], KILLED

    # 3b. ad_click never sets dm_engaged or resets streaks
    KILLED.clear()
    state = {"ignored_streak": 1}
    out = await send("ig_ad", state, ["ad_click"])
    assert out is None and not state.get("dm_engaged") and state["ignored_streak"] == 1, (out, state)
    await send("ig_ad", state, ["spam"])
    assert not KILLED and state["spam_streak"] == 1
    await send("ig_ad", state, ["spam"])
    assert KILLED == [("ig_ad", "auto: spam")], KILLED

    # 4. engaged lead survives a spam line, killed on 5 non-course in a row
    KILLED.clear()
    state = {}
    await send("ig_4", state, ["course", "spam"])
    assert not KILLED and state["dm_engaged"] and state["ignored_streak"] == 1, (KILLED, state)
    await send("ig_4", state, ["spam"] * 4)
    assert KILLED == [("ig_4", "auto: spam")], KILLED

    # 5. paid and QR-sent leads are never killed
    for st in ({"payment_status": "PAID"}, {"qr_id": "qr_123"}, {"stage": "PAYMENT_QR_SENT"}):
        KILLED.clear()
        await send("ig_5", dict(st), ["spam"] * 6)
        assert not KILLED, (st, KILLED)

    # 6. media-only (voice notes / photos) is never killed
    KILLED.clear()
    state = {}
    out = await send("ig_6", state, ["media"] * 15)
    assert out is None and not KILLED, (out, KILLED)

    # 7. WhatsApp free pre-gate: emoji-only drops silently and kills at 5; text passes through
    KILLED.clear()
    state = {}
    out_txt = await tasks._handle_whatsapp_fast_gate("919999000111", "Alzzzo", [], state, False)
    assert out_txt is None and not KILLED, "text goes to existing extractor (zero extra LLM call)"
    for _ in range(4):
        out_em = await tasks._handle_whatsapp_fast_gate("919999000111", "🔥🔥", [], state, False)
        assert out_em == ("IGNORED", "Emoji-only message skipped") and not KILLED, (out_em, KILLED)
    out_em5 = await tasks._handle_whatsapp_fast_gate("919999000111", "🔥", [], state, False)
    assert KILLED == [("919999000111", "auto: spam")] and out_em5[0] == "IGNORED", (KILLED, out_em5)
    assert cs.update_spam_state({"course": "yoga"}, "course") == (None, True)

    # 8. Silence needs proof
    for state, intent, is_lead, silent in (
        ({}, "spam", False, True), ({}, "spam", True, True), ({}, "ignore", False, True), ({}, "ignore", True, False),
        ({}, "none", True, False), ({}, "course", False, False), ({}, "greeting", False, False), ({}, "team", False, False),
        ({"payment_status": "PAID"}, "spam", True, False), ({"qr_id": "qr_1"}, "ignore", False, False),
    ):
        assert cs.stays_silent(state, intent, is_lead) is silent, (state, intent, is_lead)

    print("OK: unified spam rules verified (2x spam, 1 ignore + 1 spam safe, 5x noise, greeting neutral, "
          "ad_click unengaged, media exempt, paid/QR exempt, WA free emoji-only gate)")


asyncio.run(main())
