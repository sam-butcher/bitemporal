"""What reads and writes return."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Generic

from .interval import Interval
from .records import FactT


@dataclass(frozen=True)
class Version(Generic[FactT]):
    """One version of a fact: its content, when it held (valid) and when it was believed (system)."""
    fact: FactT
    valid: Interval
    system: Interval
    iid: str

    @property
    def is_current(self) -> bool:
        """Whether this version is still believed (it has no system end)."""
        return self.system.end is None

    def __getattr__(self, name: str) -> Any:
        # Forward field access, so ``version.daily_rate`` works. Only called for missing attributes.
        try:
            fact = self.__dict__["fact"]
        except KeyError:
            raise AttributeError(name) from None
        return getattr(fact, name)


@dataclass(frozen=True)
class WriteResult:
    """The outcome of one write: its system time, and how many versions it closed and inserted."""
    at: datetime
    superseded: int
    asserted: int
