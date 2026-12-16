"""Real-model test of the Instagram / Facebook intent check (classify_dm_async) and of the extractor's wants_hr
flag (the WhatsApp / ungated route to the HR number). Costs a few cents of OpenAI.
Run: python scripts/eval_meta_intent.py [real_cases.json] [--runs 3] [--no-extractor]

real_cases.json (keep it out of git, it holds customer messages):
    [{"text": "...", "history": [{"role": "user"|"assistant", "content": "..."}], "stage": "", "want": "C"}]
"want" lists the acceptable answers as letters: C(ourse), G(reeting), T(eam), H(R: job, teaching, staff matter), I(gnore).

FAILS on: a course enquiry marked team/ignore/hr, a team/ignore message marked course, a team message marked
ignore or hr, an HR message marked course/ignore (DM check) or not flagged wants_hr (extractor), and any
non-HR message the extractor flags wants_hr. Other mismatches (mostly greeting borderline) are only listed.
"""
import asyncio
import json
import os
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["SUPABASE_URL"] = os.environ["SUPABASE_KEY"] = ""  # classify only: nothing is read or recorded

import httpx  # noqa: F401  load it up front, as the bot does: openai breaks on one still being imported by another thread
from src.core import intent_classifier as ic

LETTER = {"course": "C", "greeting": "G", "team": "T", "hr": "H", "ignore": "I"}


def case(want, text, asked=None, stage=""):
    return {"want": want, "text": text, "stage": stage,
            "history": [{"role": "assistant", "content": asked}] if asked else []}


INVENTED = [
    # course
    case("C", "How much is the yoga class per month?"),
    case("C", "Kathak classes ki fees kitni hai aur timing kya hai?"),
    case("C", "मुझे बच्चों की डांस क्लास की जानकारी चाहिए"),
    case("C", "யோகா வகுப்புக்கு கட்டணம் எவ்வளவு?"),
    case("C", "Is there a free demo class?"),
    case("C", "Do you have offline classes in Delhi?"),
    case("C", "Mujhe guitar seekhna hai"),
    case("C", "I want private 1-on-1 lessons for my daughter"),
    case("C", "Payment link bhej do"),
    case("C", "priya.sharma@gmail.com", asked="Please share your Gmail ID so we can link your classes."),
    case("C", "7 baje wala", asked="Which batch timing works best for you?"),
    case("C", "Please stop messaging me"),
    case("C", "Payment nahi ho pa raha, QR dobara bhejo", stage="qr_pending"),
    case("C", "Mera number 9812345678 hai", asked="Please share your mobile number.", stage="paid"),
    case("C", "I want to join the guitar class also, what is the fee?", stage="paid"),
    # greeting
    case("G", "Hey there"),
    case("G", "Namaste ji"),
    case("G", "नमस्ते"),
    case("G", "வணக்கம்"),
    case("G", "Good evening"),
    # team
    case("T", "I joined your kathak class last month, I haven't got the class link today"),
    case("T", "Utsav ke photos kab milenge?"),
    case("T", "मेरा सर्टिफिकेट कब मिलेगा?"),
    case("T", "நான் ஏற்கனவே உங்கள் மாணவி, என் வகுப்பு நேரத்தை மாற்ற வேண்டும்"),
    case("H", "Are you hiring yoga instructors? I have 5 years experience"),
    case("H", "Mujhe aapke yahan dance teacher ki job chahiye"),
    case("T", "I paid yesterday but I still have no confirmation"),
    case("T", "This is a fraud, I want my money back"),
    case("T", "Can someone call me back?"),
    case("T", "Apna number do, mujhe call karna hai"),
    case("T", "I want to talk to a real person"),
    case("T", "How can my child take part in Kathak Utsav?"),
    case("T", "My classes are not showing in the app", stage="paid"),
    case("T", "What time is my class tomorrow?", stage="paid"),
    case("T", "Can someone call me before I pay?", stage="qr_pending"),
    # ignore
    case("I", "We can get you 10k real followers in a week, DM for rates"),
    case("I", "Please follow my page and like my latest reel 🙏"),
    case("I", "Vote for me in the contest, link in bio"),
    case("I", "Amazing performance! Loved it ❤️"),
    case("I", "Bahut sundar video hai 👏👏"),
    case("I", "Good morning ☀️ Have a blessed day, forward this to 10 friends"),
    case("I", "Hi dear, check out our wholesale saree collection"),
    case("I", "asdfgh"),
    case("I", "உங்கள் வீடியோ மிகவும் அருமை"),
    case("I", "हमारी डिजिटल मार्केटिंग सेवाएं लें"),
    # fresh wordings of what the first run got wrong
    case("T", "I already enrolled last week"),
    case("T", "Maine pichle mahine admission liya tha"),
    case("T", "मैं पहले से आपकी स्टूडेंट हूँ"),
    case("H", "I don't want to learn, I want to teach dance at your academy"),
    case("C", "Where are you located?"),
    case("C", "Is this genuine or fake?"),
    case("C", "videos?", asked="Would you like to choose this teacher or explore another one?"),
    case("C", "subah", asked="Are you usually free in the morning or the evening?"),
    case("C", "Tamil mein classes hoti hain kya?"),
    case("C", "ab msg mat karna"),
    case("C", "dont msg me again"),
    case("C", "Payment failed twice, what to do?", stage="qr_pending"),
    case("C", "paid, check karo", stage="qr_pending"),
    case("C", "QR scan nahi ho raha", stage="qr_pending"),
    case("C", "UPI se payment fail ho gaya", stage="qr_pending"),
    case("T", "I want my money back, this is cheating", stage="qr_pending"),
    case("C", "Teacher", asked="Which batch timing works best for you, morning or evening?"),
    case("I", "hey beautiful, be my friend"),
    case("I", "Our agency would love to partner with your brand for a campaign"),
    case("I", "Sure, when can we discuss the partnership further?",
         asked="Thanks for reaching out! Which course would you like to know more about?"),
    # HR: wants to work with us, or a staff matter
    case("H", "I want to teach yoga at your academy"),
    case("H", "Do you have any job openings for kathak teachers?"),
    case("H", "Mujhe aapke yahan job chahiye"),
    case("H", "मुझे आपके यहाँ नौकरी चाहिए"),
    case("H", "நான் உங்கள் நிறுவனத்தில் யோகா ஆசிரியராக வேலை செய்ய விரும்புகிறேன்"),
    case("H", "Sir I am a Zumba trainer, where should I send my CV?"),
    case("H", "Internship available hai kya?"),
    case("H", "Hiring hai kya?"),
    case("H", "I want to join as a dance instructor"),
    case("H", "Vacancy for music teacher?"),
    case("H", "I teach for you, my salary has not come this month"),
    case("H", "Experience letter chahiye, maine 6 mahine aapke yahan kaam kiya tha"),
    case("H", "Any part time online teaching opportunity?"),
    case("H", "Sir main aapke yahan dance teacher banna chahta hu"),
    case("H", "Please share the HR contact number"),
    case("H", "Walk-in interview for teachers?"),
    case("H", "Kya aap freelance guitar teachers hire karte hain?"),
    case("H", "I want to apply for the teacher job", asked="Which batch timing works best for you?"),
    case("H", "I want to teach, not learn", stage="paid"),
    case("H", "I am your student but I also want to work with you as an instructor", stage="paid"),
    # NOT HR: learning, or a job / teacher / interview only in passing
    case("C", "Who will be my yoga instructor?"),
    case("C", "Kathak ki teacher kaun hain?"),
    case("C", "What is the qualification of your teachers?"),
    case("C", "Will the certificate help me get a job?"),
    case("C", "Do you have a yoga teacher training course?"),
    case("C", "Is there any placement after the course?"),
    case("C", "Mujhe job hai, evening batch milegi?"),
    case("C", "I work in a company, I need a late evening batch"),
    case("C", "I want to learn spoken English for job interviews"),
    case("C", "Spoken English class se job milegi?"),
    case("C", "Kya aapki teachers certified hain?"),
    case("C", "Teachers ka experience kitna hai?"),
    case("C", "Can my daughter learn from a lady instructor?"),
    case("C", "I am a school teacher, I want to learn guitar"),
    case("C", "Mujhe interview ke liye acting sikhni hai"),
    case("C", "I want to become a professional dancer, which course should I take?"),
    case("C", "Teacher kaun hai?", asked="Which batch timing works best for you?"),
    case("C", "Sir mera naam Priya hai, main teacher hu, mujhe kathak seekhna hai"),
    # NOT HR: only saying what they do or know (real leads were once sent to HR for these)
    case("C", "I am a nurse", asked="Which batch timing suits your daily routine best?"),
    case("C", "I work at a hospital", asked="Which batch timing suits your daily routine best?"),
    case("C", "I don't have any job, I am free all day", asked="Which of these timings would you choose?"),
    case("C", "Main shop mein kaam karti hu, subah ya dopahar free hoti hu", asked="Kis timing mein aap comfortable rahenge?"),
    case("CI", "Main khud yoga instructor hu", asked="Aapko kya cheez rok rahi hai? Timing, fees, ya kuch aur?"),
    case("C", "Sarkari naukri milegi kya course ke baad?"),
    case("C", "How much pay?", asked="Fees: Rs 600 for 3 months, secure payment via Razorpay"),
    case("C", "Will this course get me a job?"),
    case("T", "Can I change my teacher? She is too fast for me", stage="paid"),
    case("T", "Teacher class me nahi aayi aaj", stage="paid"),
]


def hard_miss(want: str, got: str) -> bool:
    if got == "H":  # passes through to the AI like "course" (the extractor + this check must agree before HR is sent): harmful only if the team was needed
        return "T" in want and "H" not in want
    if want == "H":  # a job seeker silenced (ignore) or handed to a sales agent (team); "course" just leaves it to the extractor
        return got in "IT"
    if got in "TI" and want == "C":
        return True
    if got == "C" and set(want) <= {"T", "I"}:
        return True
    return got == "I" and want == "T"


async def main():
    args = sys.argv[1:]
    runs = 3
    extractor = "--no-extractor" not in args
    args = [a for a in args if a != "--no-extractor"]
    if "--runs" in args:
        at = args.index("--runs")
        runs, args = int(args[at + 1]), args[:at] + args[at + 2:]
    cases = list(INVENTED)
    if args:
        with open(args[0], encoding="utf-8") as f:
            cases += json.load(f)
    limit = asyncio.Semaphore(8)

    async def ask(c):
        async with limit:
            intent, _ = await ic.classify_dm_async(c["text"], c.get("history"), c.get("stage", ""))
            return LETTER[intent]

    async def flagged(c):  # the extractor's wants_hr: the WhatsApp / ungated route
        async with limit:
            flags = await ic.extract_intent_and_state_changes(c["text"], {}, c.get("history"))
            return bool(flags.get("wants_hr"))

    llm = ic._get_classifier_llm()
    print(f"model={llm.model_name}  cases={len(cases)} ({len(cases) - len(INVENTED)} real)  runs={runs}")
    failed = 0
    for run in range(1, runs + 1):
        answers = await asyncio.gather(*(ask(c) for c in cases))
        misses = [(c, got) for c, got in zip(cases, answers) if got not in c["want"]]
        hard = [m for m in misses if hard_miss(m[0]["want"], m[1])]
        failed += len(hard)
        print(f"\nrun {run}: {len(cases) - len(misses)}/{len(cases)} as labelled, {len(hard)} failures")
        for c, got in misses:
            mark = "FAIL" if (c, got) in hard else "    "
            print(f"  {mark} want {c['want']:<3} got {got}  {c.get('stage') or ''} {' '.join(c['text'].split())[:90]!r}")
        if extractor:
            hr = await asyncio.gather(*(flagged(c) for c in cases))
            wrong = [(c, got) for c, got in zip(cases, hr) if (got and "H" not in c["want"]) or (not got and c["want"] == "H")]
            failed += len(wrong)
            print(f"run {run} wants_hr as sent to customers (extractor AND DM check): {len(cases) - len(wrong)}/{len(cases)} right, {len(wrong)} failures")
            for c, got in wrong:
                print(f"  FAIL want {c['want']:<3} wants_hr={got!s:<5} {' '.join(c['text'].split())[:90]!r}")
    print("\nPASS" if not failed else f"\nFAIL: {failed} failures over {runs} runs")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    asyncio.run(main())
