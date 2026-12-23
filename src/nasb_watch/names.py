"""Host names from untrusted text, and how to show them safely."""

from __future__ import annotations

import re

_LABEL = r"[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?"
_NAME = re.compile(rf"(?:{_LABEL}\.)+[a-z](?:[a-z0-9-]{{0,61}}[a-z0-9])")


def clean_name(value: object) -> str | None:
    """Lowercase ASCII host name without a leading "*.", or None if it isn't one.

    Everything after this point relies on it: a name that passes holds only letters, digits,
    dots, hyphens and underscores.
    """
    if not isinstance(value, str) or len(value) > 260:
        return None
    name = value.strip().lower().removeprefix("*.").removesuffix(".")
    return name if len(name) <= 253 and _NAME.fullmatch(name) else None


def defang(name: str) -> str:
    """ "a.test" as "a[.]test", so nothing turns it into a link."""
    return name.replace(".", "[.]")


def refang(name: str) -> str:
    return name.replace("[.]", ".")


def printable(text: str) -> str:
    """Escape control characters, so text from outside can't drive the terminal."""
    return "".join(
        c if c.isprintable() else c.encode("unicode_escape").decode("ascii") for c in text
    )
