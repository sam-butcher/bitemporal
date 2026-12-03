"""Checking and normalising scalar values before they reach TypeDB."""

from __future__ import annotations

import math
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from ._errors import InvalidFactError


def utc_instant(value: Any, name: str) -> datetime:
    """``value`` as a UTC datetime. Only timezone-aware datetimes are accepted."""
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise InvalidFactError(f"{name} must be a timezone-aware datetime, got {value!r}")
    return value.astimezone(timezone.utc)


def optional_utc_instant(value: Any, name: str) -> datetime | None:
    """:func:`utc_instant`, letting None through."""
    return None if value is None else utc_instant(value, name)


def coerce_value(value: Any, value_type: type, name: str) -> Any:
    """Check ``value`` against an attribute's declared type, converting where it's lossless."""
    if value_type is float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise InvalidFactError(f"{name}: expected a float, got {value!r}")
        if not math.isfinite(value):
            raise InvalidFactError(f"{name}: TypeDB can't store {value!r}")
        return float(value)
    if value_type is int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise InvalidFactError(f"{name}: expected an int, got {value!r}")
        return value
    if value_type is Decimal:
        if isinstance(value, bool) or not isinstance(value, (Decimal, int)):
            raise InvalidFactError(f"{name}: expected a Decimal, got {value!r}")
        value = Decimal(value)
        if not value.is_finite():
            raise InvalidFactError(f"{name}: TypeDB can't store {value!r}")
        return value
    if value_type is datetime:
        return utc_instant(value, name)
    if value_type is date:
        if isinstance(value, datetime) or not isinstance(value, date):
            raise InvalidFactError(f"{name}: expected a date, got {value!r}")
        return value
    if not isinstance(value, value_type) or (value_type is not bool and isinstance(value, bool)):
        raise InvalidFactError(f"{name}: expected {value_type.__name__}, got {value!r}")
    return value
