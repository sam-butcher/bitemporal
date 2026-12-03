"""What reads and writes return."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Generic

from ._interval import Interval
from ._records import FactT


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


BeliefChange = tuple[Version[FactT] | None, Version[FactT] | None]
"""What ``diff`` returns per timeline: its version at a valid time under the earlier belief, and under
the later one. Either is None where the timeline said nothing."""


@dataclass(frozen=True)
class Revision:
    """Everything recorded at one system time: the versions it closed, and the versions it opened."""
    at: datetime
    superseded: tuple[Version[Any], ...]
    asserted: tuple[Version[Any], ...]


@dataclass(frozen=True)
class WriteResult:
    """The outcome of one write: its system time, and how many versions it closed and inserted."""
    at: datetime
    superseded: int
    asserted: int
