"""Combo list parsing.

Real combo dumps are messy: banner lines from the site that scraped them,
mixed ``:``/``;`` separators, trailing CRLF, non-ASCII local parts, duplicate
rows, and occasional ``url:email:pass`` triplets. Parsing lives here so the
bot, the CLI and the tests all agree on what a valid row is.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable, Iterator

#: A line starting with these is a banner/comment, not a credential.
_COMMENT_PREFIXES = ("#", "//", "--", "==", "DEHASHED", "HTTP")

_SEPARATORS = ":;|\t"

_EMAIL_RE = re.compile(r"^[^@\s]{1,128}@[^@\s.]{1,64}(\.[^@\s.]{1,64})+$")

# Email preceded by start-of-line or a separator, so ``site.com:user@host:pw``
# still finds the address rather than choking on the URL prefix.
_EMAIL_SEARCH = re.compile(
    r"(?:^|[" + _SEPARATORS + r"])([^@\s" + _SEPARATORS + r"]{1,128}@"
    r"[^@\s." + _SEPARATORS + r"]{1,64}(?:\.[^@\s." + _SEPARATORS + r"]{1,64})+)"
)


def is_valid_email(value: str) -> bool:
    return bool(_EMAIL_RE.match(value))


def parse_line(line: str) -> tuple[str, str] | None:
    """Parse one line into ``(email, password)`` or ``None``.

    Finds the first email-shaped token, then treats everything after the
    following separator as the password, so passwords containing ``:`` survive.
    """
    line = line.strip().lstrip("\ufeff")
    if not line or line.startswith(_COMMENT_PREFIXES):
        return None

    match = _EMAIL_SEARCH.search(line)
    if not match:
        return None

    rest = line[match.end():]
    if not rest or rest[0] not in _SEPARATORS:
        return None
    password = rest[1:].strip()
    if not password:
        return None
    return match.group(1).lower(), password


def iter_combos(lines: Iterable[str]) -> Iterator[tuple[str, str]]:
    """Yield unique ``(email, password)`` pairs from an iterable of lines."""
    seen: set[tuple[str, str]] = set()
    for line in lines:
        parsed = parse_line(line)
        if parsed and parsed not in seen:
            seen.add(parsed)
            yield parsed


def load_combos(path: str | Path) -> list[tuple[str, str]]:
    """Read a combo file into memory, de-duplicated and normalised."""
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        return list(iter_combos(handle))


def load_combo_stats(path: str | Path) -> dict:
    """Count total lines, parseable rows and unique rows without keeping them."""
    total = valid = unique = 0
    seen: set[tuple[str, str]] = set()
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            total += 1
            parsed = parse_line(line)
            if not parsed:
                continue
            valid += 1
            if parsed not in seen:
                seen.add(parsed)
                unique += 1
    return {"lines": total, "valid": valid, "unique": unique}
