"""Sources of system time. The library never takes system time from the caller directly."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Protocol

from .values import require_aware


class Clock(Protocol):
    def now(self) -> datetime:
        """The current instant, timezone-aware."""
        ...


class SystemClock:
    """UTC wall-clock time. The default."""

    def now(self) -> datetime:
        return datetime.now(timezone.utc)


class FixedClock:
    """A clock that only moves when told to. For tests and backfills."""

    def __init__(self, at: datetime):
        self._at = require_aware(at, "clock time")

    def now(self) -> datetime:
        return self._at

    def set(self, at: datetime) -> None:
        self._at = require_aware(at, "clock time")

    def advance(self, by: timedelta) -> None:
        self._at = self._at + by

