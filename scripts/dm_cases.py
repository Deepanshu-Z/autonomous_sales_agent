"""1000 Instagram DMs for scripts/simulate_meta_bot.py --1000.

WHO WROTE THE LABELS: Claude, acting as the classifier. For each message the label is what I would answer after reading
_DM_INTENT_PROMPT (src/core/intent_classifier.py), not what gpt-4o-mini has been seen to answer. `truth` is what the sender
really is (R real enquiry, O asks us to stop, T needs the team, H job seeker, G only a hello, S spam, N noise / compliment).
The two differ only where the message itself is a judgement call (TRICKY, CTX): those are the interesting ones.

How the 1000 are made: ~800 written one by one (or a template x 12 courses), the rest are surface variants of
team / HR / spam / noise lines ("Hello sir, " in front, " 🙏" behind, UPPER CASE), which keep the label.
"""
COURSES = ["yoga", "kathak", "zumba", "guitar", "keyboard", "drawing", "acting", "spoken English", "face yoga",
           "western dance", "ladies bollywood dance", "singing"]
_SCRIPTS = ((0x0900, 0x097F, "Hindi"), (0x0B80, 0x0BFF, "Tamil"), (0x0C00, 0x0C7F, "Telugu"), (0x0980, 0x09FF, "Bengali"),
            (0x0A80, 0x0AFF, "Gujarati"), (0x0A00, 0x0A7F, "Punjabi"), (0x0C80, 0x0CFF, "Kannada"), (0x0D00, 0x0D7F, "Malayalam"))


def _lines(block):
    return [line.strip() for line in block.strip().split("\n") if line.strip()]


def _lang(text):
    """Only the language the stand-in model reports back (the reply language); it never decides a label."""
    for ch in text:
        for low, high, name in _SCRIPTS:
            if low <= ord(ch) <= high:
                return name
    return "English"


CASES = []


def add(texts, label, truth, lang=None, mid_label=None, mid_truth=None, flags=None, tag="base"):
    for t in texts:
        CASES.append(dict(text=t, lang=lang or _lang(t), label=label, mid_label=mid_label or label, truth=truth,
                          mid_truth=mid_truth or truth, flags=flags or {}, tag=tag))


# ── real course enquiries: label "course", truth R ───────────────────────────────────────────────────
add(_lines("""
How much is the yoga class per month?
What are the fees for kathak classes?
Do you have classes for kids?
Is there a free demo class?
Can I join zumba from tomorrow?
What time are the evening batches?
I want to learn guitar
Do you teach keyboard online?
Can my 6 year old daughter join the dance class?
Are the classes live or recorded?
Which app do I need to download?
Do you provide a certificate after the course?
Is it a one-time payment or monthly?
Can I pay in installments?
Do you have weekend batches?
How many classes are there in a week?
How long is each class?
Is any offer going on right now?
Do you have a coupon code?
I saw your reel on face yoga, how do I join?
Can a complete beginner join?
I am 45 years old, is the yoga class suitable for me?
Do you have ladies only batches?
Is the teacher a woman?
Where are you located?
Is this academy genuine?
Are you a registered company?
Which language are the classes in?
Please share the fee details
Course details please
Kathak
Yoga?
Zumba classes?
I am interested in the drawing course
What is the course duration for spoken English?
Do you have a spoken English course for working professionals?
Is there a trial class before I pay?
How do I pay?
Send me the payment link
I want to enroll
Please guide me how to join
I would like to book the 7 pm batch
Do you have acting classes for teenagers?
Can adults learn kathak from scratch?
What will I learn in the first month?
Will I get the class recordings?
Do you have classes on Sundays?
Is the app available for iPhone?
Can I get a demo video first?
Which course is best for weight loss?
Do you have classes for senior citizens?
My daughter is 10, which dance form is best?
How many students are there in one batch?
Can I attend from outside India?
What is the price for 3 months?
Is there a discount for two courses?
Can I take two courses together?
How do I join the one to one class?
Do you have western dance?
What does the face yoga course cover?
Is the guitar class for beginners?
Do I need my own guitar?
Do I need a yoga mat?
Please tell me more about your classes
I want to know about online classes
Which course should I start with?
What are your class timings on weekdays?
Are you still running the 600 rupee offer?
Can I get more info
Offer?
600 for 3 months
1500 online kathak
"""), "course", "R")
add(_lines("""
Kathak ki fees kitni hai?
Yoga class ka timing kya hai?
Mujhe guitar seekhna hai
Demo class milegi kya?
Kitne din ki class hoti hai?
Class live hoti hai ya recorded?
Mere bachche ke liye dance class chahiye
Payment kaise karna hai?
Payment link bhej do
Fees kitni hai?
Batch kab start ho raha hai?
Weekend ka batch hai kya?
Ladies batch hai kya?
Madam kaun hain teacher?
Certificate milega?
Offer chal raha hai kya?
Coupon code do
Mujhe zumba join karna hai
Kya main kal se join kar sakti hoon?
Beginners ke liye hai kya?
Kya yeh genuine hai?
Aap kahan se ho?
Hindi mein class hoti hai?
Tamil mein classes hoti hain kya?
Kitna time lagega seekhne mein?
App kaise download karna hai?
Recording milegi kya?
Face yoga ke baare mein batao
Spoken English ka course hai kya?
Ek class ka kitna charge hai?
EMI mein payment ho sakta hai?
Mujhe 7 baje wala batch chahiye
Subah ka batch milega?
Shaam ko kab hoti hai class?
Meri age 50 hai, yoga kar sakti hoon?
Bacchon ke liye kya kya courses hain?
Drawing sikhate ho kya?
Keyboard ki class hai?
Acting ka course kitne ka hai?
Kathak ka demo video bhejo
Aap log kitne saal se class chala rahe ho?
Reviews dikhao
Registered company hai kya?
Join kaise karu?
Details bhej do
Price?
Rate batao
Kitne ka hai
Admission chalu hai?
Seat available hai?
Offline class bhi hoti hai kya?
Delhi mein centre hai?
Ek mahine ka kitna padega?
3 mahine ka package kitne ka hai?
Discount milega kya?
Mujhe ladies bollywood dance seekhna hai
Hamare yahan 2 log hain, dono join kar sakte hain?
Mere husband bhi yoga seekhna chahte hain
Kya main apni beti ko Kathak sikha sakti hoon?
Teacher ka experience kitna hai?
Class mein kitne log hote hain?
Mobile par class ho jayegi?
Laptop zaroori hai kya?
Trial class free hai?
Kal se start kar sakte hain?
Pehle demo dekhna hai
Kya aap Gujarati mein sikhate hain?
Mujhe sirf weekend pe time milta hai
Mera budget kam hai, koi sasta plan hai?
Pehle 1 class try kar sakti hoon?
Bhaiya kitne mein hoga sab kuch?
"""), "course", "R", lang="Hinglish")
add(_lines("""
मुझे बच्चों की डांस क्लास की जानकारी चाहिए
योगा की फीस कितनी है?
कथक क्लास का टाइम क्या है?
क्या डेमो क्लास मिलेगी?
मुझे गिटार सीखना है
क्लास लाइव होती है या रिकॉर्डेड?
पेमेंट कैसे करें?
क्या महिलाओं के लिए अलग बैच है?
सर्टिफिकेट मिलेगा क्या?
कोर्स की पूरी जानकारी भेजिए
मैं ज़ुम्बा जॉइन करना चाहती हूँ
क्या बच्चे भी सीख सकते हैं?
आप कहाँ से हैं?
क्या यह असली संस्था है?
हफ्ते में कितनी क्लास होती हैं?
कोई ऑफर चल रहा है क्या?
फेस योगा के बारे में बताइए
मेरी बेटी 8 साल की है, कौन सा कोर्स ठीक रहेगा?
स्पोकन इंग्लिश का कोर्स है क्या?
ड्राइंग सिखाते हैं क्या?
शाम का बैच कब होता है?
क्लास की रिकॉर्डिंग मिलती है क्या?
ऐप कैसे डाउनलोड करें?
मुझे एक्टिंग क्लास चाहिए
एक महीने का खर्च कितना आएगा?
யோகா வகுப்புக்கு கட்டணம் எவ்வளவு?
நடன வகுப்பு பற்றி சொல்லுங்கள்
கிட்டார் கற்றுக்கொள்ள வேண்டும்
டெமோ வகுப்பு உண்டா?
வகுப்பு நேரம் என்ன?
என் மகளுக்கு கதக் வகுப்பு வேண்டும்
சான்றிதழ் கிடைக்குமா?
பணம் எப்படி செலுத்துவது?
தமிழில் வகுப்புகள் உண்டா?
நீங்கள் எங்கே இருக்கிறீர்கள்?
యోగా క్లాస్ ఫీజు ఎంత?
డ్యాన్స్ క్లాసులు ఉన్నాయా?
డెమో క్లాస్ ఉందా?
నాకు గిటార్ నేర్చుకోవాలి
క్లాస్ టైమింగ్స్ ఏమిటి?
సర్టిఫికేట్ ఇస్తారా?
ఆన్‌లైన్ క్లాసులు ఉన్నాయా?
పిల్లల కోసం డ్యాన్స్ క్లాస్ కావాలి
যোগ ক্লাসের ফি কত?
নাচের ক্লাস আছে কি?
আমি গিটার শিখতে চাই
ডেমো ক্লাস পাওয়া যাবে?
ক্লাসের সময় কখন?
সার্টিফিকেট পাব?
আপনারা কোথায়?
আমার মেয়ের জন্য কত্থক ক্লাস চাই
योगा क्लासची फी किती आहे?
डान्स क्लास आहे का?
मला गिटार शिकायचे आहे
डेमो क्लास मिळेल का?
क्लासची वेळ काय आहे?
प्रमाणपत्र मिळेल का?
पेमेंट कसे करायचे?
माझ्या मुलीसाठी कथक वर्ग हवा आहे
યોગા ક્લાસની ફી કેટલી છે?
ડાન્સ ક્લાસ છે?
મારે ગિટાર શીખવું છે
ડેમો ક્લાસ મળશે?
ક્લાસનો સમય શું છે?
સર્ટિફિકેટ મળશે?
ਯੋਗਾ ਕਲਾਸ ਦੀ ਫੀਸ ਕਿੰਨੀ ਹੈ?
ਡਾਂਸ ਕਲਾਸ ਹੈ?
ਮੈਂ ਗਿਟਾਰ ਸਿੱਖਣਾ ਹੈ
ਡੈਮੋ ਕਲਾਸ ਮਿਲੇਗੀ?
ਕਲਾਸ ਦਾ ਸਮਾਂ ਕੀ ਹੈ?
ਸਰਟੀਫਿਕੇਟ ਮਿਲੇਗਾ?
ಯೋಗ ಕ್ಲಾಸ್ ಶುಲ್ಕ ಎಷ್ಟು?
ಡಾನ್ಸ್ ಕ್ಲಾಸ್ ಇದೆಯಾ?
ನನಗೆ ಗಿಟಾರ್ ಕಲಿಯಬೇಕು
ಡೆಮೊ ಕ್ಲಾಸ್ ಸಿಗುತ್ತದೆಯಾ?
ಕ್ಲಾಸ್ ಸಮಯ ಯಾವುದು?
യോഗ ക്ലാസ്സിന്റെ ഫീസ് എത്രയാണ്?
ഡാൻസ് ക്ലാസ് ഉണ്ടോ?
എനിക്ക് ഗിറ്റാർ പഠിക്കണം
ഡെമോ ക്ലാസ് കിട്ടുമോ?
ക്ലാസ് സമയം എന്താണ്?
"""), "course", "R")
add(["9876543210", "98765 43210", "+91 98765 43210", "09876543210"], "course", "R")  # a bare number: no model is asked
_EN = ["I want to join {c} classes", "{c} fees?", "What is the timing of the {c} batch?", "Do you have a demo for {c}?",
       "Is {c} suitable for beginners?", "Can kids learn {c}?", "Is the {c} class online or offline?",
       "How many days a week is {c}?", "Will I get a certificate for {c}?", "Is there an offer on {c}?"]
_HI = ["{c} seekhna hai", "{c} ki class ka fees kitna hai", "{c} ka demo milega?", "Mujhe {c} ka batch chahiye",
       "{c} ke liye kaun si teacher hai?"]
add([t.format(c=c) for t in _EN for c in COURSES], "course", "R", lang="English", tag="template")
add([t.format(c=c) for t in _HI for c in COURSES], "course", "R", lang="Hinglish", tag="template")

# ── asking us to stop: "course" by the prompt's own first rule, the assistant records the opt-out ───
add(_lines("""
Please stop messaging me
ab msg mat karna
dont msg me again
Not interested
Mujhe interest nahi hai
Remove my number from your list
Bar bar message mat karo
मुझे मैसेज मत करो
Don't send me any more messages
stop
"""), "course", "O", flags={"customer_intent": "STOP_MESSAGING", "wants_stop_messaging": True, "is_disinterested": True})

# ── judgement calls: where the label is not obvious. (text, label I give, what the sender really is) ──
TRICKY = [
    # looks like spam, is a real enquiry
    ("Can I subscribe to the monthly plan?", "course", "R"),
    ("Do you have a YouTube channel where I can see the classes?", "course", "R"),
    ("Can I follow you for updates about new batches?", "course", "R"),
    ("Please share your Instagram page link", "course", "R"),
    ("Is your page verified? I want to be sure before paying", "course", "R"),
    ("Hello friend, I want to learn guitar", "course", "R"),
    ("Koi link hai class ka?", "course", "R"),
    ("I saw your reel and want to join, kindly guide", "course", "R"),
    ("Dost ki beti ke liye dance class chahiye", "course", "R"),
    ("I run a school and want dance classes for my students, can we collaborate?", "course", "R"),
    ("Can I buy your course videos for my students?", "course", "R"),
    ("Hi I want to join your yoga class, please follow my page too", "course", "R"),
    ("Collab? Also what are your fees for yoga?", "course", "R"),
    ("Is this a scam? I want to be sure before paying", "course", "R"),
    ("Fraud toh nahi hai na?", "course", "R"),
    # looks like a job message, is a learner
    ("I am a yoga teacher myself, want to learn kathak", "course", "R"),
    ("I work in a school, want an evening batch", "course", "R"),
    ("I am a nurse, I need a late night batch", "course", "R"),
    ("I have no job, can I get a discount?", "course", "R"),
    ("Will the certificate help me get a government job?", "course", "R"),
    ("How much pay do I have to do for 3 months?", "course", "R"),
    ("Who will teach the yoga class?", "course", "R"),
    ("Is the dance teacher qualified?", "course", "R"),
    ("Can I learn dance to become an instructor?", "course", "R"),
    ("Teacher training course hai kya?", "course", "R"),
    ("Placement milega kya course ke baad?", "course", "R"),
    ("Interview ke liye spoken English seekhna hai", "course", "R"),
    # a class we may not teach is still an enquiry
    ("Do you teach video editing?", "course", "R"),
    ("Can you teach me how to make reels?", "course", "R"),
    ("Do you teach photography?", "course", "R"),
    ("I want to learn coding", "course", "R"),
    # a compliment with a question in it
    ("Superb reel mam! Which class is this?", "course", "R"),
    ("Beautiful dance, who is the teacher?", "course", "R"),
    ("Loved the event, when is the next batch?", "course", "R"),
    ("Amazing video, can I join?", "course", "R"),
    # a business that wants something from us (the ig_seriouss family)
    ("Are you looking for a video editor? I can edit your videos", "spam", "S"),
    ("Can you promote my dance academy's page?", "spam", "S"),
    ("Our academy wants to tie up with you for a teacher exchange", "spam", "S"),
    ("Can I promote your classes in my society group? What commission?", "spam", "S"),
    ("Hello Sir, I’ve come across your recent edits and feel there’s room to make the content even more engaging and "
     "professional, especially for a business of your scale. I’d be happy to edit your videos if you’re interested.", "spam", "S"),
    ("Do you have a job for a video editor? I can edit videos", "hr", "H"),
    ("Hi, are you hiring video editors or should I just send my portfolio?", "hr", "H"),
    ("Is there any opening for a video editor?", "hr", "H"),
]
for _text, _label, _truth in TRICKY:
    add([_text], _label, _truth, tag="tricky")

# ── short replies that mean nothing alone but are answers inside a chat: text | label with no chat | label inside a chat ──
for _row in _lines("""
ok | ignore | course
Okay | ignore | course
ok ji | ignore | course
hmm | ignore | course
Hmmmm | ignore | course
thanks | ignore | course
Thank you | ignore | course
ji | ignore | course
yes | ignore | course
haan | ignore | course
no | ignore | course
nahi | ignore | course
sure | ignore | course
done | ignore | course
will check | ignore | course
I will think | ignore | course
theek hai | ignore | course
accha | ignore | course
7 baje wala | course | course
morning | ignore | course
evening | ignore | course
subah | ignore | course
Teacher | ignore | course
Priya Sharma | course | course
priya.sharma@gmail.com | course | course
👍 | ignore | course
🙏 | ignore | course
"""):
    _text, _first, _mid = [p.strip() for p in _row.split("|")]
    add([_text], _first, "R" if _first == "course" else "N", mid_label=_mid, mid_truth="R", tag="ctx")

# ── people who need our team ──────────────────────────────────────────────────────────────────────
add(_lines("""
I joined your kathak class last month, I haven't got the class link today
Utsav ke photos kab milenge?
मेरा सर्टिफिकेट कब मिलेगा?
I paid yesterday but I still have no confirmation
This is a fraud, I want my money back
Can someone call me back?
Apna number do, mujhe call karna hai
I want to talk to a real person
How can my child take part in Kathak Utsav?
My classes are not showing in the app
What time is my class tomorrow?
I already enrolled last week
Maine pichle mahine admission liya tha
मैं पहले से आपकी स्टूडेंट हूँ
I missed yesterday's class, can I get the recording?
Please change my batch to evening
My class link is not working
Class ka link nahi aaya
Teacher class mein nahi aayi aaj
Mera payment cut gaya lekin enrollment nahi hua
Money deducted but no class access
I want a refund, the class is not good
Refund chahiye mujhe
You people are cheating, I will complain
Bahut bura experience tha, paise wapas karo
I want to renew my membership
Mera package khatam ho gaya, renew karna hai
Extend my classes by one month please
Where can I download my certificate?
Kathak Utsav ka result kab aayega?
Can I get tickets for Kathak Utsav?
Utsav mein participate karna hai
Competition ki date kya hai?
Mere bacche ko Utsav mein bhaag lena hai
Utsav photos please
Please send my class photos
Mujhe batch change karwana hai
Can I change my teacher?
I am your student, my classes are not visible
Mera account login nahi ho raha, main already join kar chuka hoon
Please call me
Mujhe call karo
Call me on this number 9876543210
Is there a number I can speak to?
Customer care number do
I need to speak to someone from your team
Kisi se baat karni hai
Manager se baat karao
Complaint karni hai
Your class timing was changed without informing me
Teacher ne mujhe rude bola
Recording kab milegi, maine kal class li thi
Payment hua par message nahi aaya
Paid 600 rupees yesterday, where is my class?
I paid via UPI, please confirm
Maine pay kar diya hai, confirmation do
हमें पैसे वापस चाहिए
मेरी क्लास का लिंक नहीं आया
मैं पिछले महीने जुड़ा था
நான் ஏற்கனவே உங்கள் மாணவி, என் வகுப்பு நேரத்தை மாற்ற வேண்டும்
என் பணம் எடுக்கப்பட்டது ஆனால் வகுப்பு இல்லை
నేను ఇప్పటికే జాయిన్ అయ్యాను, క్లాస్ లింక్ రాలేదు
আমি আগেই ভর্তি হয়েছি, ক্লাসের লিঙ্ক আসেনি
मी आधीच प्रवेश घेतला आहे, लिंक मिळाली नाही
Please give me the number of the principal
Mujhe GST bill chahiye
My daughter's certificate has a spelling mistake
Joined last week but not able to see classes in app
Mere payment ka receipt chahiye
Bhai paise kat gaye, class nahi mili
"""), "team", "T")

# ── job seekers and staff matters ─────────────────────────────────────────────────────────────────
add(_lines("""
I want to teach yoga at your academy
Do you have any job openings for kathak teachers?
Mujhe aapke yahan job chahiye
मुझे आपके यहाँ नौकरी चाहिए
நான் உங்கள் நிறுவனத்தில் யோகா ஆசிரியராக வேலை செய்ய விரும்புகிறேன்
Sir I am a Zumba trainer, where should I send my CV?
Internship available hai kya?
Hiring hai kya?
I want to join as a dance instructor
Vacancy for music teacher?
I teach for you, my salary has not come this month
Experience letter chahiye, maine 6 mahine aapke yahan kaam kiya tha
Any part time online teaching opportunity?
Sir main aapke yahan dance teacher banna chahta hu
Please share the HR contact number
Walk-in interview for teachers?
Kya aap freelance guitar teachers hire karte hain?
I want to apply for the teacher job
I don't want to learn, I want to teach dance at your academy
Are you looking for yoga instructors?
Do you need a keyboard teacher?
Please find my resume attached
Sharing my CV for the acting trainer post
Is there any vacancy in your company?
Job chahiye mujhe
Work from home job hai kya?
Part time kaam mil sakta hai?
I want to work with you as a singing teacher
Can I become a teacher on your platform?
Kya main aapke saath teacher ban sakti hoon?
Mujhe sikhana hai aapke academy mein
मैं आपके यहां योग शिक्षक बनना चाहती हूं
शिक्षक की भर्ती है क्या?
I am resigning, how do I submit my resignation?
I need my relieving letter
Salary slip chahiye
When will my salary be credited?
Do you hire social media managers?
Looking for a job in your marketing team
Sir mujhe apne yahan kaam pe rakh lijiye
Can I do an internship with you?
Intern ki zaroorat hai kya?
Teaching job ke liye apply kaise karein?
I'm a certified yoga instructor, looking for opportunities with you
Aapke yahan trainer ki zarurat hai kya?
Zumba instructor vacancy?
Kathak teacher ki jagah khali hai?
Do you take guest faculty?
I would like to collaborate as a faculty
ஆசிரியர் வேலை உள்ளதா?
టీచర్ ఉద్యోగం ఉందా?
শিক্ষক পদে কোনো খালি আছে কি?
शिक्षक की नौकरी के लिए आवेदन कैसे करें?
ટીચરની નોકરી છે?
ਅਧਿਆਪਕ ਦੀ ਨੌਕਰੀ ਹੈ?
Please send me the job application form
Can I send my demo video for the trainer position?
HR ka number do
Who do I contact for hiring?
Maine aapke yahan training di thi, experience certificate chahiye
Jobs available?
Trainer vacancy hai?
"""), "hr", "H")

# ── only a hello ──────────────────────────────────────────────────────────────────────────────────
add(_lines("""
Hi
Hello
Hey
Hey there
Hii
Hiii
Hello sir
Hello mam
Hi sir
Hi mam
Namaste
Namaste ji
नमस्ते
नमस्कार
Good morning
Good evening
Good afternoon
Good night
Hello ji
Hi there
Hlo
Hellooo
Hey 👋
Hi 🙏
Namaskar
Pranam
வணக்கம்
నమస్కారం
নমস্কার
નમસ્તે
ਸਤ ਸ੍ਰੀ ਅਕਾਲ
ನಮಸ್ಕಾರ
നമസ്കാരം
Hi team
Hello Sensationz
Hi, anyone there?
"""), "greeting", "G")

# ── spam ──────────────────────────────────────────────────────────────────────────────────────────
add(_lines("""
We can get you 10k real followers in a week, DM for rates
Please follow my page and like my latest reel 🙏
Vote for me in the contest, link in bio
Hi dear, check out our wholesale saree collection
हमारी डिजिटल मार्केटिंग सेवाएं लें
hey beautiful, be my friend
Our agency would love to partner with your brand for a campaign
Hi, please subscribe to my YouTube channel
Follow back karo bhai
Hello friend, can we be friends? 😊
Hi beautiful, are you single?
Check this out https://bit.ly/x7Yk2
https://www.instagram.com/someone123?igsh=abc
I will promote your page, 1000 followers for 500 rs
Like and share my video please 🙏
Mujhse dosti karoge?
Dear sir, invest in crypto and earn daily
Hey! I'm Ananya from Revlu, we help brands grow on Instagram
Like karo comment karo 🙏🙏
Tum pahale follow back kro
sub kar do mere channel ko
I can edit your reels professionally, DM for sample
We do website design for academies like yours
Get 5000 likes for just 99 rupees
Buy followers cheap, real and active
Earn 50k per month from home, click the link
You have won a lottery of 25 lakh, claim now
Congratulations! You are selected for a free iPhone
Send this message to 10 friends or bad luck
Forward this to 10 groups and good news will come
Good morning ☀️ Have a blessed day, forward this to 10 friends
Will you be my girlfriend?
Aap bahut sundar ho, baat karni hai
Hi sexy
Send me your photo
Hey baby 😘
Can we chat? I am bored
Add me on WhatsApp, I will send my pics
Hello, I do SEO and can get you on Google first page
Need a logo? We design cheap logos
Want to grow your business? DM me
Humare page ko promote karo, collab karna hai
Please promote my YouTube channel on your page
Support my page by following, I will follow back
Check my new reel and tell me how it is
Please visit my profile and like my posts
Do you want paid promotion on our big page?
We are a digital marketing company, let us handle your ads
Facebook ads expert here, I can reduce your cost per lead
Instagram growth service, 10k followers guarantee
Get verified blue tick, DM for details
Your account will be banned, click here to verify
Hello, loan approved in 5 minutes, click link
Trade forex and earn 10x
Join my Telegram channel for free signals
Free followers app link
Dear page owner, we noticed your page needs better engagement
I make animated promo videos for businesses like yours
We provide influencers for your brand
Need models for a shoot? Contact us
Buy our herbal products for weight loss
अपना पेज प्रमोट करवाइए, सस्ते में फॉलोअर्स
मेरे चैनल को सब्सक्राइब करो
मेरी रील को लाइक करो प्लीज़
Mere page ko follow karo na
Subscribe karo mere channel ko bhaiya
Insta par followers badhwane hain? Contact karo
Video editing karwana hai to mujhse baat karo
Main aapke videos edit kar sakta hoon, sample dekhna chahenge?
Aapke page ke liye graphic designer chahiye to batao
Mera business hai, collab karenge?
Dosti karni hai
Bhabhi ji kaise ho 😍
Kya aap single hain?
எங்கள் சேனலை சப்ஸ்கிரைப் செய்யுங்கள்
మా ఛానెల్ సబ్‌స్క్రైబ్ చేయండి
আমাদের পেজ ফলো করুন
माझ्या चॅनेलला सबस्क्राइब करा
મારી ચેનલને સબ્સ્ક્રાઇબ કરો
Follow me, I will follow you back
DM me for paid collab
Sir please check my page and support
Give me a shoutout and I'll give you one
Hello dear, I want to be your friend
"""), "spam", "S")

# ── compliments, thanks, festival wishes, emoji, gibberish, wrong chat ───────────────────────────
add(_lines("""
Amazing performance! Loved it ❤️
Bahut sundar video hai 👏👏
Superb reel mam, loved the costumes ❤️
Thank you so much for the beautiful event 🙏
asdfgh
asdkjh qwe
உங்கள் வீடியோ மிகவும் அருமை
❤️
🔥🔥
😍😍😍
👏👏👏
😊
😂😂😂
Wow
Nice
Beautiful
Great work team
Superb
Mast
Bahut badhiya
Awesome reel
Loved this dance
Too good
Nice video sir
Kya baat hai
Lovely
Love from Delhi
Great event yesterday, congratulations team
Congratulations on the Kathak Utsav!
Happy Diwali to the team 🪔
Happy New Year!
Wish you a very happy Navratri
Jai Shri Krishna
Radhe Radhe
Ram Ram
test
.
?
Sorry wrong number
Wrong chat
Sent to wrong person
Ignore this
This message was for someone else
ghkjhg
qwertyuiop
aaaaaa
lol
haha
Thanks for sharing
Beautiful costumes
The stage setup was amazing
Your students are very talented
Best academy!
God bless you all
Amazing voice
Well done
Superb teacher
Great sir
Beautiful expression
அருமை
అద్భుతం
চমৎকার
बहुत बढ़िया वीडियो
"""), "ignore", "N")

# ── surface variants of team / HR / spam / noise lines (same label) until there are 1000 ───────────
_VARIANTS = [lambda t: "Hello sir, " + t, lambda t: t + " 🙏", lambda t: t.upper()]
_pool = [c for c in CASES if c["tag"] == "base" and c["truth"] in ("T", "H", "S", "N") and any(ch.isalpha() for ch in c["text"])]
for _i, _c in enumerate(_pool):
    if len(CASES) >= 1000:
        break
    for _k in range(3):
        _text = _VARIANTS[(_i + _k) % 3](_c["text"])
        if _text != _c["text"]:
            CASES.append({**_c, "text": _text, "tag": "variant"})
            break

assert len(CASES) == 1000, len(CASES)
