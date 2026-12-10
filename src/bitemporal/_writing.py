"""Writing one timeline inside a transaction: the clock guard, planning changes in memory, and writing
the net result with its lock and overlap check."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from typedb.driver import Transaction

from . import _driver, _queries
from ._errors import ClockSkewError, ConcurrentWriteError, EntityNotFoundError, OverlapError
from ._interval import ValidTo
from ._model import Model
from ._reading import VersionReader
from ._records import Ref, TimelineKey
from ._results import WriteResult
from ._splice import Change, CurrentVersion, TimelineOverlay, WritePlan


class TimelineChanges:
    """One timeline's changes within a transaction, planned in memory and written at :meth:`flush`."""

    def __init__(self, tx: Transaction, timeline: TimelineKey[Any], system_time: datetime,
                 overlay: TimelineOverlay):
        self._tx = tx
        self._timeline = timeline
        self._system_time = system_time
        self._overlay = overlay

    @classmethod
    def start(cls, tx: Transaction, model: Model, timeline: TimelineKey[Any],
              system_time: datetime) -> TimelineChanges:
        """Check the clock against the timeline and read its current versions, once per transaction."""
        _check_clock(tx, timeline, system_time)
        current = VersionReader(tx, model).read(
            timeline.fact_type, [_queries.timeline_pattern(timeline), _queries.current_pattern()])
        stored = [CurrentVersion(version.iid, version.fact.content(), version.valid) for version in current]
        return cls(tx, timeline, system_time, TimelineOverlay(stored))

    def apply(self, change: Change, valid_from: datetime | None, valid_to: ValidTo) -> WriteResult:
        """Plan ``change`` against the timeline as earlier changes left it. Nothing is written yet."""
        plan = self._overlay.apply(change, valid_from, valid_to)
        return WriteResult(at=self._system_time, superseded=len(plan.closes), asserted=len(plan.inserts))

    def flush(self) -> bool:
        """Write the net result of every change, and check it. Returns whether anything was written."""
        plan = self._overlay.net_plan()
        if plan.is_empty:
            return False
        _driver.rows(self._tx, _queries.lock_timeline_query(self._timeline, self._system_time))
        self._write(plan)
        self._check_no_overlaps()
        return True

    def _write(self, plan: WritePlan) -> None:
        query, refs = _queries.splice_query(self._timeline, plan.closes, plan.inserts, self._system_time)
        if not _driver.rows(self._tx, query):
            self._raise_missing_entity(refs)

    def _raise_missing_entity(self, refs: Sequence[Ref[Any]]) -> None:
        for ref in refs:
            if not _driver.rows(self._tx, _queries.entity_exists_query(ref)):
                raise EntityNotFoundError(f"{ref!r} does not exist")
        raise ConcurrentWriteError("a version being superseded changed during the write; re-run it")

    def _check_no_overlaps(self) -> None:
        if _driver.rows(self._tx, _queries.overlapping_versions_query(self._timeline)):
            raise OverlapError(f"the write would leave overlapping current versions of {self._timeline!r}")


def _check_clock(tx: Transaction, timeline: TimelineKey[Any], system_time: datetime) -> None:
    latest = _latest_system_time(tx, timeline)
    if latest is not None and system_time <= latest:
        raise ClockSkewError(f"this write's system time, {system_time.isoformat()}, isn't later than the last write "
                             f"to {timeline!r}, at {latest.isoformat()}. Each write to a timeline needs a later "
                             "system time than the one before.")


def _latest_system_time(tx: Transaction, timeline: TimelineKey[Any]) -> datetime | None:
    for row in _driver.rows(tx, _queries.latest_system_time_query(timeline)):
        latest = row.get("latest")
        if latest is not None:
            return _driver.from_driver_value(latest.try_get_value())
    return None
