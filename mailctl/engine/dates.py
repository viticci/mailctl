"""Unix-epoch dates for the Envelope Index. Local-time day bounds for search."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from decimal import Context, Decimal
from typing import Any

_ISO_Z = "%Y-%m-%dT%H:%M:%SZ"
_DAY = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_AGE = re.compile(r"^(\d+)([dwm])$", re.IGNORECASE)
_SIZE = re.compile(r"^(\d+(?:\.\d+)?)\s*([kmgt]i?b?|b)?$", re.IGNORECASE)

_SIZE_MULT = {
    "": 1,
    "b": 1,
    "k": 1000,
    "kb": 1000,
    "kib": 1024,
    "m": 1000**2,
    "mb": 1000**2,
    "mib": 1024**2,
    "g": 1000**3,
    "gb": 1000**3,
    "gib": 1024**3,
    "t": 1000**4,
    "tb": 1000**4,
    "tib": 1024**4,
}


def epoch_to_iso(value: Any, *, zero_is_null: bool = False) -> str | None:
    """Seconds since Unix epoch → ISO 8601 UTC with a Z suffix."""
    if value is None:
        return None
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        return None
    if zero_is_null and seconds == 0:
        return None
    try:
        return datetime.fromtimestamp(seconds, tz=timezone.utc).strftime(_ISO_Z)
    except (OSError, OverflowError, ValueError):
        return None


def viewed_to_iso(value: Any) -> str | None:
    """`date_last_viewed = 0` means never viewed."""
    return epoch_to_iso(value, zero_is_null=True)


def parse_day(text: str) -> datetime:
    match = _DAY.fullmatch(text.strip())
    if not match:
        raise ValueError(f"invalid day: {text!r}")
    year, month, day = (int(part) for part in match.groups())
    return datetime(year, month, day)


def local_day_bounds(text: str) -> tuple[int, int]:
    """Inclusive local midnight of `YYYY-MM-DD` and exclusive next midnight."""
    start = parse_day(text)
    try:
        end = start + timedelta(days=1)
        return int(start.timestamp()), int(end.timestamp())
    except (OverflowError, OSError):  # 9999-12-31 has no next midnight
        raise ValueError(f"day out of range: {text!r}") from None


def parse_since(text: str) -> int:
    """`--since` value: `YYYY-MM-DD` or ISO-8601 datetime. Naive = local time."""
    raw = text.strip()
    if _DAY.fullmatch(raw):
        return local_day_bounds(raw)[0]
    if raw.endswith("Z"):
        parsed = datetime.fromisoformat(raw[:-1] + "+00:00")
    else:
        parsed = datetime.fromisoformat(raw)
    return int(parsed.timestamp())


# Ages past this (about 27,000 years) mean nothing and would overflow the query.
_MAX_DAYS = 10_000_000


def parse_age(text: str) -> int:
    """`7d` / `2w` / `1m` → seconds. `1m` is 30 days."""
    match = _AGE.fullmatch(text.strip())
    if not match:
        raise ValueError(f"invalid age: {text!r}")
    count = int(match.group(1))
    unit = match.group(2).lower()
    days = count if unit == "d" else count * 7 if unit == "w" else count * 30
    if days > _MAX_DAYS:
        raise ValueError(f"age out of range: {text.strip()[:40]!r}")
    return days * 86400


def parse_size(text: str) -> int:
    """`10k` / `1.5mb` / `2MiB` → bytes. Part of a byte is dropped."""
    match = _SIZE.fullmatch(text.strip())
    if not match:
        raise ValueError(f"invalid size: {text!r}")
    # Decimal, because 1.001 * 1000 in floating point is just under 1001.
    digits = match.group(1)
    suffix = (match.group(2) or "").lower()
    try:
        # Precision for every digit typed, plus the 13 of the largest unit.
        size = Context(prec=len(digits) + 13).multiply(Decimal(digits), _SIZE_MULT[suffix])
    except KeyError as exc:
        raise ValueError(f"invalid size: {text!r}") from exc
    if not size < 2**63:
        raise ValueError(f"size out of range: {text.strip()[:40]!r}")
    return int(size)
