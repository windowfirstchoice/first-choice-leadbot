"""Build the text Jack receives for a new lead, and the reply he can copy.

Style rules from Jack (2026-12-16): never call anyone "buddy"; only use a
smiley face if the customer used one first. 👋 ✅ 👍🏻 are fine.
"""
from dataclasses import dataclass, field
from typing import Optional

from .area import AreaMatch
from .pricing import Quote

SMILEYS = ("😊", "🙂", "😀", "😁", "😄", "☺", ":)", ":-)")


def ordinal(n: int) -> str:
    if 11 <= n % 100 <= 13:
        return f"{n}th"
    return f"{n}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th') }".replace(" ", "")


def nice_day(d) -> str:
    return f"{d.strftime('%A')} {ordinal(d.day)} {d.strftime('%B')}"


@dataclass
class Lead:
    first_name: str
    source: str
    postcode: str
    property_desc: str
    wants: str = "windows"
    customer_text: str = ""
    missing: list = field(default_factory=lambda: ["full address", "mobile number"])
    frequency_weeks: Optional[int] = None


def customer_used_smiley(text: str) -> bool:
    return any(s in (text or "") for s in SMILEYS)


def draft_reply(lead: Lead, quote: Optional[Quote], area: Optional[AreaMatch]) -> str:
    lines = [f"Hi {lead.first_name}, it's Jack from First Choice Windows And Gutters "
             f"thanks for your enquiry! 👋", ""]
    if quote:
        lines += quote.lines(lead.frequency_weeks)
        if quote.extras:
            lines.append(f"(includes your {' and '.join(quote.extras)})")
        lines += ["", "Included in the price is your doors, frames and sills ✅", ""]
    else:
        lines += ["To give you an accurate price, could you send me your address "
                  "or a couple of photos of the property?", ""]
    if area:
        lines.append(f"I am next in your area on {nice_day(area.day)}, "
                     f"would you like me to add you to the round?")
    else:
        lines.append("Let me check when I'm next in your area and I'll come back to you.")
    reply = "\n".join(lines)
    if customer_used_smiley(lead.customer_text):
        reply += " 😊"
    assert "buddy" not in reply.lower()
    return reply


def lead_text_for_jack(lead: Lead, quote: Optional[Quote], area: Optional[AreaMatch]) -> str:
    out = [f"NEW LEAD ({lead.source})",
           f"{lead.first_name}, {lead.property_desc}, {lead.postcode}",
           f"Wants: {lead.wants}"]
    if quote:
        extra = f" incl. {' + '.join(quote.extras)}" if quote.extras else ""
        out.append(f"Price: £{quote.four_weekly} 4-wkly / £{quote.eight_weekly} 8-wkly{extra}")
    else:
        out.append("Price: NOT IN PRICE LIST - you need to price this one")
    if area:
        near = f" ({', '.join(area.streets)})" if area.streets else ""
        out.append(f"Next in area: {area.day.strftime('%a %-d %b')}, "
                   f"{area.jobs_nearby} jobs in same {area.match}{near}")
    else:
        out.append("Next in area: no day found near this postcode - check it")
    if lead.missing:
        out.append(f"Still need: {', '.join(lead.missing)}")
    out += ["", "Reply to copy:", draft_reply(lead, quote, area)]
    return "\n".join(out)


# --- Short text for Jack (Jack chose "short text plus a copy link", 2026-12-16) ---
GSM7 = set("@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?"
           "¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà")


def sms_segments(text: str) -> int:
    if all(c in GSM7 for c in text):
        return 1 if len(text) <= 160 else -(-len(text) // 153)
    units = len(text.encode("utf-16-le")) // 2
    return 1 if units <= 70 else -(-units // 67)


def short_text_for_jack(lead: Lead, quote: Optional[Quote], area: Optional[AreaMatch],
                        link: str) -> str:
    price = (f"£{quote.four_weekly} 4wk / £{quote.eight_weekly} 8wk" if quote
             else "NEEDS PRICING")
    day = area.day.strftime("%a %-d %b") if area else "no day found"
    txt = (f"New lead ({lead.source}): {lead.first_name}, {lead.property_desc}, "
           f"{lead.postcode}. {price}. Next in area {day}.\nReply ready: {link}")
    txt = "".join(c if c in GSM7 else "" for c in txt)  # keep it to cheap plain text
    return txt


def reply_only_text(lead: Lead, quote: Optional[Quote], area: Optional[AreaMatch]) -> str:
    """Jack's choice (2026-12-16): the text he gets is just the reply to send the customer."""
    return draft_reply(lead, quote, area)
