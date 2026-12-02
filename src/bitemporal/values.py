"""Checking and normalising scalar values before they reach TypeDB."""

from __future__ import annotations

import math
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from .errors import InvalidFactError


def require_aware(value: datetime, where: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise InvalidFactError(f"{where} must be timezone-aware, got {value!r}")
    return value


def coerce_value(value: Any, value_type: type, where: str) -> Any:
    """Check ``value`` against an attribute's declared type, converting where it's lossless."""
    if value_type is float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise InvalidFactError(f"{where}: expected a float, got {value!r}")
        if not math.isfinite(value):
            raise InvalidFactError(f"{where}: TypeDB can't store {value!r}")
        return float(value)
    if value_type is int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise InvalidFactError(f"{where}: expected an int, got {value!r}")
        return value
    if value_type is Decimal:
        if isinstance(value, bool) or not isinstance(value, (Decimal, int)):
            raise InvalidFactError(f"{where}: expected a Decimal, got {value!r}")
        value = Decimal(value)
        if not value.is_finite():
            raise InvalidFactError(f"{where}: TypeDB can't store {value!r}")
        return value
    if value_type is datetime:
        if not isinstance(value, datetime):
            raise InvalidFactError(f"{where}: expected a datetime, got {value!r}")
        return require_aware(value, where).astimezone(timezone.utc)
    if value_type is date:
        if isinstance(value, datetime) or not isinstance(value, date):
            raise InvalidFactError(f"{where}: expected a date, got {value!r}")
        return value
    if not isinstance(value, value_type) or (value_type is not bool and isinstance(value, bool)):
        raise InvalidFactError(f"{where}: expected {value_type.__name__}, got {value!r}")
    return value
