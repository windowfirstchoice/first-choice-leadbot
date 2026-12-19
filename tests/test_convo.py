"""Step 2: the bot carries the chat itself (Facebook, Claude and CleanRound replaced by fakes)."""
import hashlib, hmac, json, os, tempfile, re
os.environ.update(DB_PATH=tempfile.mktemp(), META_APP_SECRET="s", META_VERIFY_TOKEN="v",
                  ADMIN_KEY="k", ANTHROPIC_API_KEY="x", BOT_REPLIES="on")
from fastapi.testclient import TestClient
from leadbot import app as A
from leadbot.convo import clean_mobile, next_step
from tests.test_core import VISITS

# ---- pure rules ----
assert clean_mobile("07700 900123") == "07700900123"
assert clean_mobile("+44 7700 900123") == "07700900123"
assert clean_mobile("01724 123456") is None
base = {"name": "Sarah", "four": 18, "eight": 22, "day_text": "Monday 4th January"}
s = next_step(base, {"intent": "decline"}, "")
assert s.status == "closed" and "No problem" in s.say
assert next_step(base, {"intent": "question"}, "").handover
assert next_step(base, {"intent": "other"}, "").handover          # "I'll think about it"
s = next_step(base, {"intent": "accept"}, "yes please :)")
assert s.status == "need_frequency" and "£18" in s.say and s.say.endswith("😊")
s = next_step(base, {"intent": "accept", "frequency_weeks": 8}, "yes 8 weekly")
assert s.status == "need_address" and "😊" not in s.say
st = {**base, "frequency": 8, "asking": "mobile", "asks": {"mobile": 2}, "address": "12 Ashby Road, DN16 2AB"}
assert next_step(st, {"intent": "other", "mobile": "no"}, "").handover   # asked twice already

# ---- full chat through the webhook ----
emails, sent = [], []
A.DEBOUNCE_SECONDS = 0
A.email_jack = lambda subject, body, said="": emails.append((subject, body))
A.meta.first_name = lambda psid: "Sarah"
def fake_send(psid, text):
    sent.append((psid, text)); return f"bot{len(sent)}"
A.meta.send_text = fake_send
from leadbot.area import next_day_near as _ndn
async def fake_area(pc): return _ndn(pc, VISITS)
A.cleanround.next_day_near = fake_area
def fake_extract(chat, name):
    t = " ".join(x for _, x in chat).lower()
    return {"kind": "new_enquiry", "service": "gutters" if "gutter" in t else "windows",
            "postcode": "DN16 3ZZ", "town": None, "house_type": "semi", "bedrooms": 3,
            "conservatory": False, "extension": False, "first_name": name, "frequency_weeks": None}
A.extract = fake_extract
def fake_follow(chat):
    last = [t for w, t in chat if w == "Customer"][-1].lower()
    if "different day" in last:
        return {"intent": "question", "frequency_weeks": None, "address": None, "mobile": None}
    m = re.search(r"07\d{9}", last)
    return {"intent": "accept", "frequency_weeks": 4 if "4" in last else None,
            "address": "12 Ashby Road, Scunthorpe DN16 3ZZ" if "road" in last else None,
            "mobile": m.group(0) if m else None}
A.read_followup = fake_follow

c = TestClient(A.app)
def post(psid, mid, text, echo=False, app_id=None):
    m = {"mid": mid, "text": text}
    if echo: m["is_echo"] = True
    if app_id: m["app_id"] = app_id
    ev = {"sender": {"id": "PAGE" if echo else psid}, "recipient": {"id": psid if echo else "PAGE"}, "message": m}
    body = json.dumps({"object": "page", "entry": [{"messaging": [ev]}]}).encode()
    sig = "sha256=" + hmac.new(b"s", body, hashlib.sha256).hexdigest()
    assert c.post("/webhook", content=body, headers={"X-Hub-Signature-256": sig,
                  "Content-Type": "application/json"}).status_code == 200

post("u1", "m1", "How much for a 3 bed semi DN16 3ZZ?")
assert len(sent) == 1 and "£18" in sent[0][1] and "Monday 4th January" in sent[0][1] and not emails
post("u1", "e1", sent[0][1], echo=True, app_id="1676866640851193")   # echo of the bot's own message
post("u1", "m2", "Yes please, 4 weekly")
assert "address" in sent[-1][1], sent[-1]
post("u1", "m3", "12 Ashby Road")
assert "Mobile" in sent[-1][1], sent[-1]
post("u1", "m4", "07700900123")
assert "confirmed for Monday 4th January" in sent[-1][1]
assert len(emails) == 1 and emails[0][0].startswith("Booking to approve: Sarah, Mon 4 Jan - £18 4-weekly"), emails
url = re.search(r"https?://\S+/approve/(\S+)", emails[0][1]).group(1)
assert "Approve" in c.get(f"/approve/{url}").text and len(sent) == 4     # GET doesn't send anything
r = c.post(f"/approve/{url}")
assert "Booked" in r.text and "all booked in for your first clean on Monday 4th January" in sent[-1][1], sent[-1]
assert "Nothing to approve" in c.post(f"/approve/{url}").text or "isn't valid" in c.post(f"/approve/{url}").text

# Customer asks something off-script: Jack gets it, the bot stops.
post("u2", "n1", "Price for 3 bed semi DN16 3ZZ?")
post("u2", "n2", "Could you do a different day?")
assert emails[-1][0].startswith("Needs you: Sarah"), emails[-1]
n = len(sent); post("u2", "n3", "hello?"); assert len(sent) == n

# Jack replies himself: the bot stays out.
post("u3", "p1", "Price for 3 bed semi DN16 3ZZ?")
post("u3", "p2", "Hi Sarah I'll pop round", echo=True)
n = len(sent); post("u3", "p3", "Yes please 4 weekly"); assert len(sent) == n

# Gutters: no price, so Jack gets the draft by email and nothing is sent.
n, e = len(sent), len(emails)
post("u4", "q1", "How much to clear my gutters DN16 3ZZ?")
assert len(sent) == n and len(emails) == e + 1

# Switch off: back to emails only.
assert c.get("/autoreply", params={"key": "k", "on": "false"}).json() == {"bot_replies": "off"}
n = len(sent); post("u5", "r1", "Price for 3 bed semi DN16 3ZZ?"); assert len(sent) == n
print("CONVO TEST PASSED")

# Reset a chat (testing from Jack's own account): it starts fresh.
ref = A._ref("u3")
assert c.get("/reset", params={"key": "k", "chat": ref}).json()["chats_reset"] == 1
assert c.get("/reset", params={"key": "bad", "chat": ref}).status_code == 403
c.get("/autoreply", params={"key": "k", "on": "true"})
n = len(sent); post("u3", "p9", "Price for 3 bed semi DN16 3ZZ?"); assert len(sent) == n + 1
print("RESET TEST PASSED")

# Claude's structured output rejects an enum alongside a nullable type: keep schemas enum-free there.
from leadbot.extract import SCHEMA, FOLLOW_SCHEMA
for sch in (SCHEMA, FOLLOW_SCHEMA):
    for name, prop in sch["properties"].items():
        assert not (isinstance(prop.get("type"), list) and "enum" in prop), name

# An error while handling a chat still reaches Jack.
def boom(chat, name): raise RuntimeError("x")
A.extract = boom
e = len(emails); post("u9", "z1", "Price for 3 bed semi DN16 3ZZ?")
assert len(emails) == e + 1 and "error" in emails[-1][0], emails[-1]
print("SCHEMA + ERROR TEST PASSED")
