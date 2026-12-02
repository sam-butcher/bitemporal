"""Checking and normalising scalar values before they reach TypeDB."""

from __future__ import annotations

import math
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from .errors import InvalidFactError


def require_aware(value: datetime, name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise InvalidFactError(f"{name} must be timezone-aware, got {value!r}")
    return value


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
        if not isinstance(value, datetime):
            raise InvalidFactError(f"{name}: expected a datetime, got {value!r}")
        return require_aware(value, name).astimezone(timezone.utc)
    if value_type is date:
        if isinstance(value, datetime) or not isinstance(value, date):
            raise InvalidFactError(f"{name}: expected a date, got {value!r}")
        return value
    if not isinstance(value, value_type) or (value_type is not bool and isinstance(value, bool)):
        raise InvalidFactError(f"{name}: expected {value_type.__name__}, got {value!r}")
    return value
