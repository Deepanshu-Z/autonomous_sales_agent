"""
Self-check: the CRM "Message lead" QR preview accepts only batches that exist in the course data, prices them
in code, and refuses everything else with a reason. Also: a draft is approved at most once. Offline: no AI,
no Razorpay, no WhatsApp (Redis is replaced by an in-memory fake).

    venv\\Scripts\\python scripts\\check_outreach_qr.py
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.pop("TEST_QR_AMOUNT", None)
from src.core.pricing_engine import calculate_exact_fee
from src.services import crm_outreach as co
from src.services.crm_outreach import OutreachError, _merge, validate_qr

NEW = {"stage": "NEW"}


def ok(wanted, state=NEW):
    return validate_qr(wanted, state)


def refused(wanted, *words, state=NEW):
    try:
        validate_qr(wanted, state)
    except OutreachError as e:
        msg = str(e)
        assert e.status == 422 and msg.startswith(co.QR_ERROR), msg
        for w in words:
            assert w.lower() in msg.lower(), f"{w!r} not in {msg!r}"
        return msg
    raise AssertionError(f"accepted but should be refused: {wanted}")


# 1. Valid batches pass, with canonical names and the exact price from pricing_engine.
d = ok({"course": "ladies dance", "package": "1 month", "timing": "6-7 pm", "teacher": "aditi"})
assert (d["course"], d["package"], d["teacher"], d["timing"]) == ("ladies_dance", "1 Month", "Aditi Vyas", "6:00 PM to 7:00 PM"), d
assert d["amount"] == calculate_exact_fee("ladies_dance", "1 Month")["final_payable_amount"], d
assert d["days"] == "Monday to Friday", d

d = ok({"course": "kathak", "package": "3 months", "timing": "5:00 PM to 6:00 PM", "teacher": "Madhuri", "days": "wed/fri"})
assert (d["teacher"], d["days"]) == ("Ms. Madhuri", "Wednesday/Friday"), d

# Only one teacher for that slot: the teacher is filled in.
d = ok({"course": "ladies_dance", "package": "1 Month", "timing": "4:00 PM to 5:00 PM"})
assert d["teacher"] == "Gresi Gurung", d

# Every batch x teacher x package the CRM form offers is accepted, exactly as the form sends it.
combos = 0
for c in co.course_options():
    for b in c["batches"]:
        for t in b["teachers"]:
            for p in c["packages"]:
                d = ok({"course": c["id"], "package": p["duration"], "timing": b["time"], "teacher": t, "days": b["days"]})
                assert (d["teacher"], d["amount"]) == (t, p["amount"]), (c["id"], b, t, p, d)
                combos += 1
assert combos > 100, combos

# 2. Wrong details are refused, naming the problem.
refused({"course": "ladies dance", "package": "1 month", "timing": "6-7pm", "teacher": "madhuri"}, "madhuri", "does not teach")
refused({"course": "ladies_dance", "package": "1 Month", "timing": "6:00 PM to 7:00 PM", "teacher": "Gresi Gurung"}, "does not teach")
refused({"course": "ladies_dance", "package": "1 Month", "timing": "3:00 AM to 4:00 AM", "teacher": "Aditi Vyas"}, "not offered")
refused({"course": "ladies_dance", "package": "2 Weeks", "timing": "6-7 pm", "teacher": "aditi"}, "not a", "package")
refused({"course": "ladies_dance", "timing": "6-7 pm", "teacher": "aditi"}, "pick a package")
refused({"course": "ladies_dance", "package": "1 Month", "teacher": "aditi"}, "pick a batch timing")
refused({"course": "kathak", "package": "1 Month", "timing": "5:00 PM to 6:00 PM"}, "pick a teacher")
refused({"course": "kathak", "package": "1 Month", "timing": "5:00 PM to 6:00 PM", "teacher": "Madhuri"}, "pick the days")
refused({"course": "kathak", "package": "1 Month", "timing": "4:00 PM to 5:00 PM", "teacher": "Madhuri", "days": "sat/sun"}, "not 'sat/sun'")
refused({"course": "guitar", "package": "1 Month"}, "only through the sensationz app")
refused({"course": "underwater basket weaving", "package": "1 Month"}, "not found")
refused({}, "pick a course")

# 3. A lead stuck on the (discontinued) free-trial path still gets the QR an admin picked.
trial = {"stage": "TRIAL_REQUESTED", "wants_trial": True}
ok({"course": "yoga", "package": "1 Month", "timing": "8:00 AM to 9:00 AM", "teacher": "Prachi"}, state=trial)

# 4. Admin fields win; missing ones come from the lead's own picks, but only for the same course.
lead = {"course": "kathak", "package": "1 Month", "timing": "5:00 PM to 6:00 PM", "teacher": "Ms. Madhuri", "days": "Tuesday/Thursday"}
assert _merge(lead, {"package": "3 Months"})["teacher"] == "Ms. Madhuri"
assert _merge(lead, {"course": "Kathak", "package": "3 Months"})["timing"] == "5:00 PM to 6:00 PM"
assert "timing" not in _merge(lead, {"course": "yoga", "package": "1 Month"})


# 5. Approve/reject: once only, and a refused send stays pending (nothing went out).
class FakeRedis:
    def __init__(self):
        self.kv, self.lists = {}, {}

    def set(self, k, v, nx=False, ex=None):
        if nx and k in self.kv:
            return None
        self.kv[k] = v
        return True

    def get(self, k):
        return self.kv.get(k)

    def delete(self, k):
        self.kv.pop(k, None)

    def lrange(self, k, a, b):
        return self.lists.get(k, [])[a:b + 1]

    def pipeline(self):
        r = self

        class P:
            def lpush(self, k, v): r.lists.setdefault(k, []).insert(0, v)
            def ltrim(self, k, a, b): r.lists[k] = r.lists.get(k, [])[a:b + 1]
            def expire(self, *a): pass
            def execute(self): pass
        return P()


co._redis = FakeRedis()
sent = []


async def fake_send(phone, text):
    sent.append(text)
    return ("not_sent", "Interakt rejected the message (400)") if text == "fail me" else ("sent", None)


async def noop(*a, **k):
    pass


co._send_text = fake_send
import src.state.chat_history as ch
import src.state.csv_logger as cl
ch.save_message_async = noop
cl.log_message_async = noop


async def flow():
    d = co._new_draft("919999999999", "message", "admin@x", text="Hello!")
    a = await co.decide(d["id"], "approve", "admin@x", "Hello, edited!")
    assert a["status"] == "sent" and a["finalText"] == "Hello, edited!" and a["edited"], a
    try:
        await co.decide(d["id"], "approve", "admin@x")
        raise AssertionError("second approve went through")
    except OutreachError as e:
        assert e.status == 409, e
    assert sent == ["Hello, edited!"], sent

    d = co._new_draft("919999999999", "message", "admin@x", text="fail me")
    a = await co.decide(d["id"], "approve", "admin@x")
    assert a["status"] == "pending" and "rejected" in a["error"], a   # can be fixed and approved again
    a = await co.decide(d["id"], "approve", "admin@x", "now fine")
    assert a["status"] == "sent", a

    d = co._new_draft("919999999999", "message", "admin@x", text="never")
    a = await co.decide(d["id"], "reject", "admin@x")
    assert a["status"] == "rejected" and "never" not in sent, a
    assert [x["status"] for x in co._log("919999999999")] == ["rejected", "sent", "sent"]

    for bad in ("nope", "0" * 32):
        try:
            await co.decide(bad, "approve", "admin@x")
            raise AssertionError("unknown draft accepted")
        except OutreachError as e:
            assert e.status == 404, e


asyncio.run(flow())
print("check_outreach_qr: all checks passed")
