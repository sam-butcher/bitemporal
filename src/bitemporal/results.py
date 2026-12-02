"""What reads and writes return."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Generic, overload

from .interval import Interval
from .model import F
from .values import require_aware


@dataclass(frozen=True)
class Version(Generic[F]):
    """One version of a fact: its content, when it held (valid) and when it was believed (system)."""
    fact: F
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


class Timeline(Sequence[Version[F]]):
    """A timeline's versions as believed at one system time, in valid-time order. What ``history()`` returns.

    The versions don't overlap in valid time, so at any instant at most one of them holds.
    """

    def __init__(self, versions: Iterable[Version[F]]):
        self._versions = tuple(sorted(versions, key=lambda v: v.valid.start))

    @overload
    def __getitem__(self, index: int) -> Version[F]: ...
    @overload
    def __getitem__(self, index: slice) -> Timeline[F]: ...
    def __getitem__(self, index: int | slice) -> Version[F] | Timeline[F]:
        if isinstance(index, slice):
            return Timeline(self._versions[index])
        return self._versions[index]

    def __len__(self) -> int:
        return len(self._versions)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Timeline):
            return self._versions == other._versions
        return isinstance(other, Sequence) and list(self._versions) == list(other)

    __hash__ = None  # type: ignore[assignment]  # equal to lists, so not hashable

    def __repr__(self) -> str:
        return f"Timeline({list(self._versions)!r})"

    def at(self, t: datetime) -> Version[F] | None:
        """The version that holds at valid time ``t``, or None if the fact didn't hold then."""
        t = require_aware(t, "t")
        for v in self._versions:
            if v.valid.contains(t):
                return v
        return None

    def to_rows(self) -> list[dict[str, Any]]:
        """One flat dict per version: each field's value, then ``valid_from``, ``valid_to``,
        ``system_from`` and ``system_to``. Role players stay ``Ref``s; open ends are None."""
        rows = []
        for v in self._versions:
            rows.append({**{name: getattr(v.fact, name) for name in type(v.fact).fields()},
                         "valid_from": v.valid.start, "valid_to": v.valid.end,
                         "system_from": v.system.start, "system_to": v.system.end})
        return rows


@dataclass(frozen=True)
class WriteResult:
    """The outcome of one write: its system time, and how many versions it closed and inserted."""
    at: datetime
    superseded: int
    asserted: int
