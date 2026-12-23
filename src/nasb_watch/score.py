"""Score one host name, with a plain reason for every point.

egy-ioc decides whether a name looks like an Egyptian brand and why. This adds a second look:
who owns the site, which words stand next to the brand, and where it is hosted. The points are
a rule of thumb for the order of review. They are not a probability.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Literal

from egy_ioc import analyze_host
from egy_ioc.brands import BRANDS_BY_ID, Brand

from nasb_watch.known import known_owner

HIGH, MEDIUM = 60, 40
NEW_DAYS = 30

_BASE: dict[str, tuple[int, str]] = {
    "official_domain_in_name": (60, "a real domain of {} is written inside another domain"),
    "homoglyph": (50, "letters that look like a name of {}"),
    "typo": (30, "one letter away from a name of {}"),
    "contains_brand": (30, "contains a name of {}"),
    "brand_label": (10, "contains the short name of {}"),
}
_LURE, _EGYPT, _FREE, _NEW = 20, 15, 10, 20
_OTHER_MEANING = -20
_PHILIPPINES = ".ph"

# Matched as a whole word, because they are short or common inside other words.
_LURE_WORDS = frozenset({"apk", "card", "code", "help", "kyc", "otp", "pay", "pin", "win"})
# Also matched when glued to the start or end of a word: "vodafonecash", "loginfawry".
_LURE_PARTS = (
    "account",
    "activate",
    "bank",
    "bonus",
    "cash",
    "claim",
    "confirm",
    "gift",
    "login",
    "online",
    "payment",
    "prize",
    "refund",
    "reward",
    "secure",
    "security",
    "signin",
    "support",
    "transfer",
    "unlock",
    "update",
    "verif",
    "wallet",
)
_EGYPT_WORDS = frozenset({"cairo", "eg", "egy", "egypt", "masr", "misr"})


@dataclass(frozen=True, slots=True)
class Hit:
    name: str
    site: str
    brand: str
    score: int
    reasons: tuple[str, ...]


Skip = Literal["known", "weak"]


def _words(host: str, site: str, brand: Brand) -> list[str]:
    """Words of the name, without the public suffix and without the brand itself."""
    suffix = site.partition(".")[2]
    text = host.removesuffix("." + suffix)
    for own in brand.official:
        text = text.replace(own, ".")
    for own in sorted(brand.tokens, key=len, reverse=True):  # also as "insta-pay"
        text = re.sub("[.-]?".join(own), ".", text)
    return [w for w in re.split(r"[._-]+", text) if w and w not in brand.short_tokens]


def _lure(words: list[str]) -> str | None:
    for w in words:
        if w in _LURE_WORDS:
            return w
        for part in _LURE_PARTS:
            if w.startswith(part) or w.endswith(part):
                return "verify" if part == "verif" else part
    return None


def check(name: str) -> Hit | Skip | None:
    """None if no brand is in the name. "known": a real owner's site. "weak": a short brand
    name with nothing else that points to Egypt or to a scam."""
    info = analyze_host(name)
    if info is None or info.lookalike is None or info.reason is None:
        return None
    if known_owner(info.site):
        return "known"
    brand = BRANDS_BY_ID[info.lookalike]
    points, text = _BASE[info.reason]
    reasons = [text.format(brand.name)]
    words = _words(info.host, info.site, brand)
    lure = _lure(words)
    egypt = next((w for w in words if w in _EGYPT_WORDS), None)
    if info.reason == "brand_label" and lure is None and egypt is None:
        return "weak"
    if lure:
        points += _LURE
        reasons.append(f'also says "{lure}"')
    if egypt:
        points += _EGYPT
        reasons.append(f'also says "{egypt}"')
    if info.free_hosting:
        points += _FREE
        reasons.append("on a free host, where anyone can take a name")
    if brand.id == "instapay" and info.site.endswith(_PHILIPPINES):
        points += _OTHER_MEANING
        reasons.append("InstaPay is also a payment service in the Philippines")
    return Hit(info.host, info.site, brand.id, points, tuple(reasons))


def age_points(registered: date | None, first_seen: date) -> tuple[int, str] | None:
    """Extra points when the domain was new at the time of its certificate."""
    if registered is None:
        return None
    days = (first_seen - registered).days
    if not 0 <= days <= NEW_DAYS:
        return None
    return _NEW, f"registered {days} day{'s' * (days != 1)} before the certificate"


def level(score: int) -> str:
    return "high" if score >= HIGH else "medium" if score >= MEDIUM else "low"
