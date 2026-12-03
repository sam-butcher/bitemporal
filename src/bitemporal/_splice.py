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
from typing import Literal

from ._edits import SequenceEdit
from ._errors import GapError, InvalidFactError
from ._interval import Interval, UntilNextChange, ValidTo
from ._records import Content


@dataclass(frozen=True)
class CurrentVersion:
    """A current version of a timeline: one read from the database (``id`` is its IID), or one that an
    earlier change in the same transaction added."""
    id: str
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


def values_written(change: Change) -> Content:
    """The field values a change itself supplies: Replace's content, Patch's delta, nothing for Retract."""
    if isinstance(change, Replace):
        return change.content
    if isinstance(change, Patch):
        return change.delta
    return {}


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

def end_of_change(current: Sequence[CurrentVersion], start: datetime) -> datetime | None:
    """Where ``UNTIL_NEXT_CHANGE`` ends for a write from ``start``: the end of the version covering
    ``start``; failing that, the start of the next version; failing that, open."""
    for version in current:
        if version.valid.contains(start):
            return version.valid.end
    later_starts = [version.valid.start for version in current if version.valid.start > start]
    return min(later_starts) if later_starts else None


def earliest_start(current: Sequence[CurrentVersion]) -> datetime | None:
    """The start of the earliest version, or None for an empty timeline."""
    return min((version.valid.start for version in current), default=None)


def resolve_window(current: Sequence[CurrentVersion], valid_from: datetime | None,
                   valid_to: ValidTo) -> Interval | None:
    """Turn a write's ``valid_from``/``valid_to`` arguments into the concrete window ``W``.

    ``valid_to=UNTIL_NEXT_CHANGE`` becomes :func:`end_of_change`. ``valid_from=None`` (with
    ``valid_to=None``) means the whole timeline: it starts at :func:`earliest_start`, and an empty
    timeline gives None, as there is no valid time to write over.
    """
    if valid_from is None:
        assert valid_to is None, "only retract() omits valid_from, and it then requires valid_to=None"
        valid_from = earliest_start(current)
        if valid_from is None:
            return None
    end = end_of_change(current, valid_from) if isinstance(valid_to, UntilNextChange) else valid_to
    return Interval(valid_from, end)


# --------------------------------------------------------------------------- planning

def plan_splice(current: Sequence[CurrentVersion], change: Change, window: Interval) -> WritePlan:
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
    left_unchanged: list[Interval] = []
    for version in overlapping:
        new_content = _content_after(change, version.content)
        if new_content is not None and dict(new_content) == dict(version.content):
            left_unchanged.append(version.valid)
            continue
        closes.append(version.id)
        if version.valid.start < start:
            inserts.append(NewVersion(version.content, Interval(version.valid.start, start)))
        if end is not None and (version.valid.end is None or version.valid.end > end):
            inserts.append(NewVersion(version.content, Interval(end, version.valid.end)))
        if isinstance(change, Patch) and new_content is not None:
            inserts.append(NewVersion(new_content, _clip(version.valid, window)))
    if isinstance(change, Replace):
        inserts += [NewVersion(change.content, piece) for piece in _uncovered(window, left_unchanged)]

    inserts.sort(key=lambda version: version.valid.start)
    return WritePlan(tuple(closes), tuple(inserts))


def _content_after(change: Change, content: Content) -> Content | None:
    """What a version's content becomes under the change, or None if the change removes it."""
    if isinstance(change, Patch):
        return _patched(content, change.delta)
    if isinstance(change, Replace):
        return change.content
    return None


def _patched(content: Content, delta: Content) -> Content:
    """``content`` with ``delta`` applied: each value replaces the field's, and each sequence edit
    changes the field's elements."""
    return {**content, **{name: value.applied_to(content[name]) if isinstance(value, SequenceEdit) else value
                          for name, value in delta.items()}}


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


def _check_covered(versions_by_start: Sequence[CurrentVersion], start: datetime, end: datetime | None) -> None:
    """Raise GapError unless the (non-overlapping) versions cover ``[start, end)`` without a gap."""
    cursor: datetime | None = start
    for version in versions_by_start:
        assert cursor is not None
        if version.valid.start > cursor:
            raise GapError(f"no version holds over [{cursor.isoformat()}, {version.valid.start.isoformat()})")
        cursor = version.valid.end
        if cursor is None or (end is not None and cursor >= end):
            return
    assert cursor is not None
    gap_end = "∞" if end is None else end.isoformat()
    raise GapError(f"no version holds over [{cursor.isoformat()}, {gap_end})")


# --------------------------------------------------------------------------- composing changes

class TimelineOverlay:
    """A timeline's current versions while a transaction changes them, before anything is written.

    Each change is planned against the overlay's state, so several changes to one timeline compose.
    :meth:`net_plan` is what needs writing: the stored versions that were closed, and the new versions
    that are still current. A version added and then superseded within the transaction is never written.
    """

    def __init__(self, stored: Sequence[CurrentVersion]):
        self._stored = list(stored)
        self._current = list(stored)
        self._added = 0

    def apply(self, change: Change, valid_from: datetime | None, valid_to: ValidTo) -> WritePlan:
        """Plan ``change`` against the current state and apply it. Returns that change's own plan."""
        window = resolve_window(self._current, valid_from, valid_to)
        plan = WritePlan() if window is None else plan_splice(self._current, change, window)
        closed = set(plan.closes)
        self._current = [version for version in self._current if version.id not in closed]
        self._current += [self._added_version(new_version) for new_version in plan.inserts]
        return plan

    def net_plan(self) -> WritePlan:
        current_ids = {version.id for version in self._current}
        stored_ids = {version.id for version in self._stored}
        closes = tuple(version.id for version in self._stored if version.id not in current_ids)
        inserts = sorted((NewVersion(version.content, version.valid)
                          for version in self._current if version.id not in stored_ids),
                         key=lambda new_version: new_version.valid.start)
        return WritePlan(closes, tuple(inserts))

    def _added_version(self, new_version: NewVersion) -> CurrentVersion:
        self._added += 1
        return CurrentVersion(f"added-{self._added}", new_version.content, new_version.valid)
