"""Step 2 (hands-off): what the bot says next in a Messenger chat after the quote.

Pure functions only, so the conversation rules can be tested without Facebook or Claude.
The flow copies Jack's own (see chat-style.md): quote and day -> which frequency ->
full address -> mobile -> "I'll get that confirmed" -> Jack approves -> confirmation.
Anything the bot can't handle is handed to Jack by email and the bot stops in that chat.
"""
import re
from dataclasses import dataclass, field
from typing import Optional

SMILEYS = ("😊", "🙂", "😀", "😁", "😄", "☺", ":)", ":-)")
MAX_ASKS = 2          # ask for the same thing at most twice, then hand to Jack

_MOBILE = re.compile(r"^(?:\+?44|0)7\d{9}$")


def clean_mobile(raw: Optional[str]) -> Optional[str]:
    """A UK mobile in 07... form, or None if it doesn't look like one."""
    if not raw:
        return None
    digits = re.sub(r"[^\d+]", "", raw)
    if not _MOBILE.match(digits):
        return None
    return "0" + digits[-10:]


def looks_like_address(raw: Optional[str]) -> bool:
    """A house number or name plus a street, roughly. Claude extracts; this is a sanity check."""
    return bool(raw) and len(raw.strip()) >= 8 and bool(re.search(r"[A-Za-z]{3}", raw))


def _smiley(customer_text: str) -> str:
    return " 😊" if any(s in (customer_text or "") for s in SMILEYS) else ""


@dataclass
class Step:
    """What to do now. say: message to send the customer (None = send nothing).
    status: the chat's new status. handover: reason to email Jack and stop. book: email Jack
    the booking to approve."""
    status: str
    say: Optional[str] = None
    handover: Optional[str] = None
    book: bool = False
    updates: dict = field(default_factory=dict)


def next_step(state: dict, follow: dict, customer_text: str) -> Step:
    """state: what we know (name, four, eight, day_text, frequency, address, mobile, asks).
    follow: Claude's reading of the latest messages (intent, frequency_weeks, address, mobile)."""
    intent = follow.get("intent")
    name = state.get("name") or "there"
    if intent == "decline":
        return Step("closed", say="No problem at all, thanks for getting in touch 👍🏻")
    if intent == "question":
        return Step("handed_to_jack", handover="They asked something the bot can't answer")

    upd = {}
    freq = state.get("frequency") or follow.get("frequency_weeks")
    if freq in (4, 8):
        upd["frequency"] = freq
    addr = state.get("address") or (follow.get("address") if looks_like_address(follow.get("address")) else None)
    if addr:
        upd["address"] = addr
    mob = state.get("mobile") or clean_mobile(follow.get("mobile"))
    if mob:
        upd["mobile"] = mob

    asking = state.get("asking")             # what the bot asked last, if anything
    if intent != "accept" and not asking:
        # Right after the quote, a reply that isn't a yes (e.g. "thanks, I'll think about it").
        return Step("handed_to_jack", handover="They replied to the quote but didn't say yes",
                    updates=upd)

    asks = dict(state.get("asks") or {})
    smile = _smiley(customer_text)
    if "frequency" not in upd and state.get("four") and state.get("eight"):
        q, key = (f"Would you like it doing every 4 weeks (£{state['four']}) or every 8 weeks "
                  f"(£{state['eight']})?{smile}", "frequency")
    elif "address" not in upd:
        q, key = "Can I take your full address please and I'll get you added on to my system 👍🏻", "address"
    elif "mobile" not in upd:
        q, key = "Last question. Mobile phone number please as it helps with reminder texts", "mobile"
    else:
        say = (f"Thank you {name}, that's everything I need. I'll get you confirmed for "
               f"{state.get('day_text') or 'your first clean'} shortly 👍🏻")
        return Step("awaiting_approval", say=say, book=True, updates={**upd, "asking": None})
    if asks.get(key, 0) >= MAX_ASKS:
        return Step("handed_to_jack", handover=f"Couldn't get their {key}", updates=upd)
    asks[key] = asks.get(key, 0) + 1
    return Step(f"need_{key}", say=q, updates={**upd, "asking": key, "asks": asks})


def confirmation(state: dict, customer_text: str = "") -> str:
    day = state.get("day_text")
    first = f"for your first clean on {day}" if day else ""
    msg = (f"Hi {state.get('name') or 'there'}, you're all booked in {first} ✅ "
           f"Thank you, Jack").replace("  ", " ")
    assert "buddy" not in msg.lower()
    return msg + _smiley(customer_text).rstrip()


def booking_email(state: dict, approve_url: str) -> tuple[str, str]:
    freq = state.get("frequency")
    price = state.get("four") if freq == 4 else state.get("eight") if freq == 8 else None
    subject = (f"Booking to approve: {state.get('name')}, {state.get('day_short') or 'day to agree'}"
               f" - £{price} {freq}-weekly" if price else
               f"Booking to approve: {state.get('name')}, {state.get('day_short') or 'day to agree'}")
    body = "\n".join([
        f"Approve and send them the confirmation: {approve_url}",
        "",
        f"Name: {state.get('name')}",
        f"Address: {state.get('address')}",
        f"Mobile: {state.get('mobile')}",
        f"Property: {state.get('property') or '-'}",
        f"Clean: every {freq} weeks, £{price}" if price else "Clean: frequency not agreed",
        f"First clean: {state.get('day_text') or 'not agreed'}",
        "",
        "Add them to CleanRound and send your payment sign-up link as usual.",
        "If you'd rather sort it yourself, just reply to them in Messenger: the bot stops "
        "in any chat you reply to.",
    ])
    return subject, body
