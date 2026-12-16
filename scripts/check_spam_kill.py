"""Self-check: on Instagram / Facebook, clear spam (like / subscribe / friend request / pitch) switches the AI off for the
lead at once, noise (emoji, gibberish) after 5 in a row, and a genuine lead is never switched off: a course / team / HR
message resets the run, a lead who has asked one survives a spam line, a greeting resets, paid and QR-sent leads are
exempt, WhatsApp is untouched. Whether a message IS spam is the model's call: scripts/eval_meta_intent.py tests that.
Offline: fake classifier, kill switch, Telegram and state.
Run: python scripts/check_spam_kill.py
"""
import asyncio
import os
import sys
import time

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

# Before any src import: .env points at the live database. load_dotenv never overrides what is already set.
for _key in ("SUPABASE_URL", "SUPABASE_KEY", "REDIS_URL", "UPSTASH_REDIS_REST_URL", "UPSTASH_REDIS_REST_TOKEN",
             "OPENROUTER_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
    os.environ[_key] = ""
os.environ["OPENAI_API_KEY"] = "offline-check"

from src.workers import tasks
import src.core.meta_loader as meta_loader

KILLED, ALERTS, REPLIES, SAVED = [], [], [], []
VERDICT = [None]


async def fake_intent(text, history, state, has_course, ad_click=False):
    return VERDICT[0], "English"


async def fake_alert(phone, reason, message="", name=""):
    ALERTS.append((phone, reason))
    return True


async def fake_save(phone, state):
    SAVED.append(phone)


async def fake_reply(*a, **kw):
    REPLIES.append(a)


async def no_note(phone):
    return {}


tasks._meta_dm_intent, tasks.alert_team_async, tasks.save_user_state_async = fake_intent, fake_alert, fake_save
tasks.handle_ai_reply_async = fake_reply
tasks.kill_ai = lambda phone, by, agent=None: KILLED.append((phone, by))
meta_loader.get_commenter_note_async = no_note


async def send(phone, state, intents, mode="on"):
    """Feed the intents one by one; returns the (action, reason) of the last message."""
    out = None
    for intent in intents:
        VERDICT[0] = intent
        out = await tasks._meta_gate(phone, "msg", [], state, mode, False, time.time(), {})
    return out


async def main():
    # 1. clear spam on the first message: the AI is switched off at once, silently, the team is told
    KILLED.clear(); ALERTS.clear()
    out = await send("ig_1", {}, ["spam"])
    assert KILLED == [("ig_1", "auto: spam")] and out[0] == "IGNORED" and not REPLIES, (KILLED, out)
    assert len(ALERTS) == 1 and "clear spam" in ALERTS[0][1], ALERTS

    # 2. noise: 4 in a row is not enough, the 5th switches it off
    KILLED.clear()
    state = {}
    await send("ig_2", state, ["ignore"] * 4)
    assert not KILLED and state["ignored_streak"] == 4, (KILLED, state)
    await send("ig_2", state, ["ignore"])
    assert KILLED == [("ig_2", "auto: spam")], KILLED

    # 3. a course / team / HR message or a greeting resets the run: a genuine lead is never switched off
    for reset in ("course", "team", "hr", "greeting"):
        KILLED.clear()
        state = {}
        await send("ig_3", state, ["ignore"] * 4 + [reset] + ["ignore"] * 4)
        assert not KILLED, (reset, KILLED, state)

    # 4. a lead who has asked a course question is not switched off for a single spam line, but spam still counts
    KILLED.clear()
    state = {}
    await send("ig_4", state, ["course", "spam"])
    assert not KILLED and state["dm_engaged"] and state["ignored_streak"] == 1, (KILLED, state)
    await send("ig_4", state, ["spam"] * 4)
    assert KILLED == [("ig_4", "auto: spam")], "five non-course messages in a row still end it"

    # 5. paid and QR-sent leads are never switched off
    for state in ({"payment_status": "PAID"}, {"qr_id": "qr_123"}, {"stage": "PAYMENT_QR_SENT"}):
        KILLED.clear()
        await send("ig_5", dict(state), ["spam"] + ["ignore"] * 6)
        assert not KILLED, (state, KILLED)

    # 6. log mode: nothing is switched off, the AI answers as usual, the team hears once per lead
    KILLED.clear(); ALERTS.clear(); REPLIES.clear()
    state = {}
    out1 = await send("ig_6", state, ["spam"], mode="log")
    out2 = await send("ig_6", state, ["spam", "ignore"], mode="log")
    assert out1 is None and out2 is None and not KILLED, (out1, out2, KILLED)
    assert len([a for _, a in ALERTS if "would switch the AI off" in a]) == 1, ALERTS  # a later spam line stays quiet

    # 7. a failing Telegram alert never stops the switch-off
    KILLED.clear()

    async def dead_alert(*a, **kw):
        raise RuntimeError("telegram down")
    tasks.alert_team_async = dead_alert
    try:
        await send("ig_7", {}, ["spam"])
    except RuntimeError:
        pass
    assert KILLED == [("ig_7", "auto: spam")], "the kill happens before the alert"
    tasks.alert_team_async = fake_alert

    # 8. WhatsApp is never gated, whatever the setting
    os.environ["META_INTENT_GATE"] = "on"
    assert tasks._meta_gate_mode("919999000333") == "off" and tasks._meta_gate_mode("ig_1") == "on"
    print("OK: clear spam switches the AI off at once, noise after 5 in a row; course / team / HR / greeting reset it; "
          "engaged, paid and QR-sent leads survive a spam line; log mode only reports; WhatsApp untouched")


asyncio.run(main())
