"""Smoke test of the webhook with Facebook, Claude, CleanRound and Twilio replaced by fakes."""
import hashlib, hmac, json, os, tempfile, asyncio
os.environ.update(DB_PATH=tempfile.mktemp(), META_APP_SECRET="s", META_VERIFY_TOKEN="v",
                  ADMIN_KEY="k", ANTHROPIC_API_KEY="x")
from fastapi.testclient import TestClient
from leadbot import app as A
from tests.test_core import VISITS

sent = []
A.DEBOUNCE_SECONDS = 0
A.email_jack = lambda subject, body, said="": sent.append(subject + "\n\n" + body)
A.meta.first_name = lambda psid: "Sarah"
from leadbot.area import next_day_near as _ndn
async def fake_area(pc): return _ndn(pc, VISITS)
A.cleanround.next_day_near = fake_area
def fake_extract(chat, name):
    t = " ".join(x for _, x in chat).lower()
    if "skip" in t:
        return {"kind": "existing_customer"}
    return {"kind": "new_enquiry", "service": "windows", "postcode": "DN16 3ZZ", "town": None,
            "house_type": "semi", "bedrooms": 3, "conservatory": True, "extension": False,
            "first_name": name}
A.extract = fake_extract

c = TestClient(A.app)
assert c.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "v",
                                 "hub.challenge": "123"}).text == "123"

def post(psid, mid, text, echo=False):
    m = {"mid": mid, "text": text}
    if echo: m["is_echo"] = True
    ev = {"sender": {"id": "PAGE" if echo else psid}, "recipient": {"id": psid if echo else "PAGE"}, "message": m}
    body = json.dumps({"object": "page", "entry": [{"messaging": [ev]}]}).encode()
    sig = "sha256=" + hmac.new(b"s", body, hashlib.sha256).hexdigest()
    return c.post("/webhook", content=body, headers={"X-Hub-Signature-256": sig,
                                                     "Content-Type": "application/json"})

assert c.post("/webhook", content=b"{}", headers={"X-Hub-Signature-256": "sha256=bad"}).status_code == 403
assert post("u1", "m1", "How much for a 3 bed semi with conservatory, DN16 3ZZ?").status_code == 200
assert len(sent) == 1 and "Monday 4th January" in sent[0] and "£23" in sent[0], sent
post("u1", "m2", "Also gutters?")            # already texted: no second text
post("u2", "m3", "Can you skip me next week")  # existing customer: no text
post("u3", "m4", "Hi thanks for getting in touch with First Choice Cleaning!", echo=True)
post("u4", "m5", "Price for 3 bed semi DN16 3ZZ?")
post("u4", "m6", "Hi Sarah, I can do that", echo=True)  # Jack answered himself before the bot
print(len(sent), "email(s) sent to Jack (expected 2)")
assert len(sent) == 2
print(sent[0])
print("WEBHOOK TEST PASSED")
