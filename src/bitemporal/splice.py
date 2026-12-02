"""The write planner: one pure function behind every write (design §4.1).

    Over the valid interval W = [a, b), as of system time T, change what the timeline says.

The plan doesn't carry T: every close and insert in a transaction shares one T, which the caller
applies when writing the plan (design §4.3).

The planner never touches the database. It takes the timeline's current versions and returns which
to close in system time and which new versions to insert, all at the same system time. A version
whose content the change leaves as it is is not touched: a write records a new belief only where
the belief actually changes.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from .errors import GapError, InvalidFactError
from .interval import Interval, UntilNextChange, ValidTo
from .records import Content


@dataclass(frozen=True)
class StoredVersion:
    """A current version of a timeline, as read from the database."""
    iid: str
    content: Content
    valid: Interval


OnGap = Literal["error", "skip"]
"""What a Patch does with valid time in its window that no version covers."""


@dataclass(frozen=True)
class Replace:
    """The content over the window becomes ``content``."""
    content: Content


@dataclass(frozen=True)
class Patch:
    """Each version overlapping the window has ``delta`` applied; other fields keep their values.

    Valid time in the window that no version covers is a gap: there is nothing there to patch.
    ``on_gap="error"`` (the default) rejects the write; ``on_gap="skip"`` patches the covered parts
    and leaves the gaps empty.
    """
    delta: Content
    on_gap: OnGap = "error"

    def __post_init__(self) -> None:
        if self.on_gap not in ("error", "skip"):
            raise InvalidFactError(f"on_gap must be 'error' or 'skip', got {self.on_gap!r}")


@dataclass(frozen=True)
class Retract:
    """The timeline says nothing over the window."""


Change = Replace | Patch | Retract


def apply_delta(content: Content, delta: Content) -> dict[str, Any]:
    return {**content, **delta}


@dataclass(frozen=True)
class NewVersion:
    content: Content
    valid: Interval


@dataclass(frozen=True)
class WritePlan:
    closes: tuple[str, ...] = ()
    inserts: tuple[NewVersion, ...] = ()

    @property
    def is_empty(self) -> bool:
        return not self.closes and not self.inserts


# --------------------------------------------------------------------------- resolving the window

def end_of_change(current: Sequence[StoredVersion], start: datetime) -> datetime | None:
    """Where ``UNTIL_NEXT_CHANGE`` ends for a write from ``start``: the end of the version covering
    ``start``; failing that, the start of the next version; failing that, open."""
    for version in current:
        if version.valid.contains(start):
            return version.valid.end
    later_starts = [version.valid.start for version in current if version.valid.start > start]
    return min(later_starts) if later_starts else None


def earliest_start(current: Sequence[StoredVersion]) -> datetime | None:
    """The start of the earliest version, or None for an empty timeline."""
    return min((version.valid.start for version in current), default=None)


def resolve_window(current: Sequence[StoredVersion], valid_from: datetime | None,
                   valid_to: ValidTo) -> Interval | None:
    """Turn a write's ``valid_from``/``valid_to`` arguments into the concrete window ``W``.

    ``valid_to=UNTIL_NEXT_CHANGE`` becomes :func:`end_of_change`. ``valid_from=None`` means the whole
    timeline (retracting everything), so ``valid_to`` must then be None too; it starts at
    :func:`earliest_start`, and an empty timeline gives None: there is no valid time to write over.
    """
    if valid_from is None:
        if valid_to is not None:
            raise InvalidFactError("valid_to needs a valid_from; with neither, the whole timeline is retracted")
        valid_from = earliest_start(current)
        if valid_from is None:
            return None
    end = end_of_change(current, valid_from) if isinstance(valid_to, UntilNextChange) else valid_to
    return Interval(valid_from, end)


# --------------------------------------------------------------------------- planning

def plan_splice(current: Sequence[StoredVersion], change: Change, window: Interval) -> WritePlan:
    """Plan ``change`` over the valid-time window ``W``.

    The plan carries no system time: the caller stamps every close and insert with the transaction's
    single ``T`` (design §4.3).
    """
    start, end = window.start, window.end
    overlapping = sorted((version for version in current if version.valid.overlaps(window)),
                         key=lambda version: version.valid.start)

    if isinstance(change, Patch) and change.on_gap == "error":
        _check_covered(overlapping, start, end)

    closes: list[str] = []
    inserts: list[NewVersion] = []
    unchanged: list[Interval] = []  # versions the change leaves as they are
    for version in overlapping:
        new_content = _content_after(change, version.content)
        if new_content is not None and dict(new_content) == dict(version.content):
            unchanged.append(version.valid)
            continue
        closes.append(version.iid)
        if version.valid.start < start:
            inserts.append(NewVersion(version.content, Interval(version.valid.start, start)))
        if end is not None and (version.valid.end is None or version.valid.end > end):
            inserts.append(NewVersion(version.content, Interval(end, version.valid.end)))
        if isinstance(change, Patch) and new_content is not None:
            inserts.append(NewVersion(new_content, _clip(version.valid, window)))
    if isinstance(change, Replace):
        inserts += [NewVersion(change.content, piece) for piece in _uncovered(window, unchanged)]

    inserts.sort(key=lambda version: version.valid.start)
    return WritePlan(tuple(closes), tuple(inserts))


def _content_after(change: Change, content: Content) -> Content | None:
    """What a version's content becomes under the change, or None if the change removes it."""
    if isinstance(change, Patch):
        return apply_delta(content, change.delta)
    if isinstance(change, Replace):
        return change.content
    return None


def _clip(valid: Interval, window: Interval) -> Interval:
    """The part of ``valid`` inside ``window`` (they overlap)."""
    end = valid.end if window.end is None else (window.end if valid.end is None else min(valid.end, window.end))
    return Interval(max(valid.start, window.start), end)


def _uncovered(window: Interval, covered: Sequence[Interval]) -> Iterator[Interval]:
    """The maximal pieces of ``window`` that the sorted, disjoint ``covered`` intervals miss."""
    cursor: datetime | None = window.start
    for interval in covered:
        if cursor is None:
            return
        if interval.start > cursor:
            yield Interval(cursor, interval.start)
        cursor = interval.end
    if cursor is not None and (window.end is None or cursor < window.end):
        yield Interval(cursor, window.end)


def _check_covered(overlapping: Sequence[StoredVersion], start: datetime, end: datetime | None) -> None:
    """Raise GapError unless the versions cover ``[start, end)`` without a gap."""
    cursor: datetime | None = start
    for version in overlapping:  # sorted, non-overlapping
        assert cursor is not None
        if version.valid.start > cursor:
            raise GapError(f"no version holds over [{cursor.isoformat()}, {version.valid.start.isoformat()})")
        cursor = version.valid.end
        if cursor is None or (end is not None and cursor >= end):
            return
    assert cursor is not None
    gap_end = "∞" if end is None else end.isoformat()
    raise GapError(f"no version holds over [{cursor.isoformat()}, {gap_end})")
