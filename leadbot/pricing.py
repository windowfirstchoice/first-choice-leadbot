"""Window cleaning prices.

Source: windowfirstchoice.com/prices (Dec 2026), with Jack's change on
2026-12-16 that a 2/3-bed semi every 4 weeks is 18 GBP, not 17 GBP.
Anything not in this table returns None so the lead goes to Jack to price.
"""
from dataclasses import dataclass
from typing import Optional

# (house_type, bedroom_band) -> {weeks: price in pounds}
WINDOW_PRICES = {
    ("semi", "2-3"): {4: 18, 8: 22},
    ("semi", "4"): {4: 19, 8: 24},
    ("detached", "2-3"): {4: 19, 8: 24},
    ("detached", "4"): {4: 21, 8: 26},
}
CONSERVATORY = 5
EXTENSION = 4


def bedroom_band(bedrooms: int) -> Optional[str]:
    if bedrooms in (2, 3):
        return "2-3"
    if bedrooms == 4:
        return "4"
    return None


@dataclass
class Quote:
    four_weekly: int
    eight_weekly: int
    extras: list

    def lines(self, frequency_weeks=None):
        four = f"4 weekly window cleaning £{self.four_weekly}"
        eight = f"8 weekly window cleaning £{self.eight_weekly}"
        # Lead with the frequency the customer asked for.
        return [eight, four] if frequency_weeks == 8 else [four, eight]


def quote_windows(house_type: str, bedrooms: int,
                  conservatory: bool = False, extension: bool = False) -> Optional[Quote]:
    band = bedroom_band(bedrooms)
    row = WINDOW_PRICES.get((house_type.lower().strip(), band)) if band else None
    if row is None:
        return None
    add = 0
    extras = []
    if conservatory:
        add += CONSERVATORY
        extras.append("conservatory")
    if extension:
        add += EXTENSION
        extras.append("extension")
    return Quote(row[4] + add, row[8] + add, extras)
