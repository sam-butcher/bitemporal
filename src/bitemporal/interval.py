"""Half-open time intervals, ``[start, end)``, and the ``UNTIL_NEXT_CHANGE`` write argument.

An :class:`Interval` is always a span that could be stored on a version: it has a start, and an end
that is either after the start or ``None`` (open-ended).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from .errors import InvalidFactError


@dataclass(frozen=True, slots=True)
class Interval:
    start: datetime
    end: datetime | None = None

    def __post_init__(self) -> None:
        if self.end is not None and self.end <= self.start:
            raise InvalidFactError(f"interval end {self.end} must be after its start {self.start}")

    @property
    def is_open(self) -> bool:
        return self.end is None

    def contains(self, t: datetime) -> bool:
        return self.start <= t and (self.end is None or t < self.end)

    def overlaps(self, other: Interval) -> bool:
        return (other.end is None or self.start < other.end) and (self.end is None or other.start < self.end)

    def __str__(self) -> str:
        end = "∞" if self.end is None else self.end.isoformat()
        return f"[{self.start.isoformat()}, {end})"


class UntilNextChange:
    """The type of :data:`UNTIL_NEXT_CHANGE`. It has a single instance."""

    _instance: UntilNextChange | None = None

    def __new__(cls) -> UntilNextChange:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "UNTIL_NEXT_CHANGE"


UNTIL_NEXT_CHANGE = UntilNextChange()
"""Default ``valid_to`` for writes: the change holds from ``valid_from`` until the next
recorded change, i.e. until the end of the version that covers ``valid_from``. It is resolved to a
concrete end before the write is planned, so it never appears in an :class:`Interval`."""

ValidTo = datetime | None | UntilNextChange
"""A write's ``valid_to`` argument: an instant, ``None`` (open-ended) or ``UNTIL_NEXT_CHANGE``."""
