"""Scoring, skip rules and reasons, on reserved names only."""

from __future__ import annotations

from datetime import date

import pytest
from egy_ioc import domains

from nasb_watch import score
from nasb_watch.known import KNOWN, known_owner
from nasb_watch.score import Hit, age_points, check, level


def _hit(name: str) -> Hit:
    result = check(name)
    assert isinstance(result, Hit), (name, result)
    return result


@pytest.mark.parametrize(
    ("name", "points", "expected"),
    [
        ("web.vodafone.com.eg.shop.test", 60, "high"),  # real domain inside another one
        ("instapay-login-eg.test", 65, "high"),
        ("vodafonecash.test", 50, "medium"),  # the word is glued to the brand
        ("xn--cbeg-ok-rog.test", 50, "medium"),  # Cyrillic letter
        ("1nstapay.test", 50, "medium"),
        ("instapey.test", 30, "low"),  # typo
        ("fawry-recipes.test", 30, "low"),
        ("nbe-login.test", 30, "low"),
        ("nbe-login-egypt.test", 45, "medium"),
    ],
)
def test_points(name: str, points: int, expected: str) -> None:
    hit = _hit(name)
    assert (hit.score, level(hit.score)) == (points, expected), hit.reasons


def test_reasons_are_plain_text() -> None:
    assert _hit("instapay-login-eg.test").reasons == (
        "contains a name of InstaPay",
        'also says "login"',
        'also says "eg"',
    )


@pytest.mark.parametrize("name", ["integrations-cbe.test", "bdc.shop.test", "ipn-staging.test"])
def test_short_names_need_a_second_sign(name: str) -> None:
    assert check(name) == "weak"


@pytest.mark.parametrize("name", ["shop.test", "orange-recipes.test", "www.nbe.com.eg", "x"])
def test_ordinary_and_official_names_are_not_hits(name: str) -> None:
    assert check(name) is None


@pytest.mark.parametrize(
    "name", ["instapay.test", "insta-pay.test", "banque-misr.test", "telecomegypt.test"]
)
def test_a_brand_name_is_not_its_own_second_sign(name: str) -> None:
    """The "pay", "misr" and "egypt" in these names belong to the brand."""
    assert len(_hit(name).reasons) == 1


def test_known_owners_are_skipped_with_all_their_names() -> None:
    assert check("login.vodafone.co.uk") == "known"
    assert known_owner("x.gov.eg") == "Egyptian government"
    assert known_owner("shop.test") is None
    # A known domain inside someone else's name is not covered by the list.
    assert isinstance(check("vodafone.co.uk.shop.test"), Hit)
    for site in KNOWN:
        assert site == site.lower()
        assert check(site) in ("known", None), site


def test_free_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(domains, "FREE_HOSTING", frozenset({"freehost.test"}))
    hit = _hit("www.evil-fawry.freehost.test")
    assert (hit.site, hit.score) == ("evil-fawry.freehost.test", 40)
    assert "free host" in hit.reasons[-1]


def test_instapay_in_the_philippines(monkeypatch: pytest.MonkeyPatch) -> None:
    before = _hit("instapay-login.test").score
    monkeypatch.setattr(score, "_PHILIPPINES", ".test")
    hit = _hit("instapay-login.test")
    assert hit.score == before - 20
    assert "Philippines" in hit.reasons[-1]
    assert _hit("fawry-login.test").score == before


def test_points_for_a_new_domain() -> None:
    seen = date(2026, 12, 23)
    assert age_points(date(2026, 12, 20), seen) == (20, "registered 3 days before the certificate")
    assert age_points(date(2026, 11, 23), seen) is not None
    assert age_points(date(2026, 11, 22), seen) is None
    assert age_points(date(2027, 1, 1), seen) is None
    assert age_points(None, seen) is None
