"""Find Jack's next working day near a lead's postcode.

Uses upcoming visits from CleanRound (date, postcode, street). Matches on the
postcode sector first (e.g. "DN16 3"), then the district ("DN16"). No outside
postcode service is needed.
"""
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date
from typing import Iterable, Optional

COVERED_TOWNS = [
    "Scunthorpe", "Brigg", "Broughton", "Messingham",
    "Kirton in Lindsey", "Bottesford", "Hibaldstow", "Scawby",
]

_PC = re.compile(r"^\s*([A-Z]{1,2}\d[A-Z\d]?)\s*(\d)([A-Z]{2})?\s*$", re.I)


def split_postcode(pc: str):
    """Return (district, sector) e.g. ('DN16', 'DN16 3'), or (None, None)."""
    m = _PC.match(pc or "")
    if not m:
        return None, None
    district = m.group(1).upper()
    return district, f"{district} {m.group(2)}"


@dataclass
class Visit:
    day: date
    postcode: str
    street: str = ""


@dataclass
class AreaMatch:
    day: date
    match: str          # "sector" or "district"
    jobs_nearby: int
    streets: list


def next_day_near(lead_postcode: str, visits: Iterable[Visit],
                  after: Optional[date] = None) -> Optional[AreaMatch]:
    district, sector = split_postcode(lead_postcode)
    if not district:
        return None
    visits = [v for v in visits if after is None or v.day > after]
    for level, key in (("sector", sector), ("district", district)):
        by_day = {}
        for v in visits:
            d, s = split_postcode(v.postcode)
            if (s if level == "sector" else d) == key:
                by_day.setdefault(v.day, []).append(v)
        if by_day:
            day = min(by_day)
            hits = by_day[day]
            streets = [s for s, _ in Counter(v.street for v in hits if v.street).most_common(3)]
            return AreaMatch(day, level, len(hits), streets)
    return None
