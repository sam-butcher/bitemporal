"""Timelines: all the versions of one fact.

:class:`Timeline` is a timeline's versions as believed at one system time. :class:`TimelineHandle` is
the public handle on one timeline: its reads, and its writes, each committed in a transaction of its own.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any, Generic, overload

from . import _queries
from ._context import Context
from ._errors import OverlapError
from ._interval import UNTIL_NEXT_CHANGE, Interval, ValidTo
from ._reading import read_versions
from ._records import FactT, TimelineKey
from ._results import Period, Version, WriteResult
from ._splice import OnGap
from ._transaction import TimelineWriter, Transaction
from ._values import optional_utc_instant, utc_instant

if TYPE_CHECKING:
    import pandas

TIME_COLUMNS = ("valid_from", "valid_to", "system_from", "system_to")


class Timeline(Sequence[Version[FactT]]):
    """A timeline's versions as believed at one system time, in valid-time order. What ``history()`` returns.

    The versions don't overlap in valid time, so at any instant at most one of them holds.
    """

    def __init__(self, versions: Iterable[Version[FactT]]):
        self._versions = tuple(sorted(versions, key=lambda version: version.valid.start))

    @overload
    def __getitem__(self, index: int) -> Version[FactT]: ...
    @overload
    def __getitem__(self, index: slice) -> Timeline[FactT]: ...
    def __getitem__(self, index: int | slice) -> Version[FactT] | Timeline[FactT]:
        if isinstance(index, slice):
            return Timeline(self._versions[index])
        return self._versions[index]

    def __len__(self) -> int:
        return len(self._versions)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Timeline) and self._versions == other._versions

    def __hash__(self) -> int:
        return hash(self._versions)

    def __repr__(self) -> str:
        return f"Timeline({list(self._versions)!r})"

    def at(self, instant: datetime) -> Version[FactT] | None:
        """The version that holds at valid time ``instant``, or None if the fact didn't hold then."""
        instant = utc_instant(instant, "instant")
        for version in self._versions:
            if version.valid.contains(instant):
                return version
        return None

    def coalesced(self) -> list[Period[FactT]]:
        """One :class:`Period` for each stretch of valid time over which the fact held without changing:
        adjacent versions with equal content are merged. Versions with a gap between them stay apart."""
        periods: list[Period[FactT]] = []
        for version in self._versions:
            last = periods[-1] if periods else None
            if last is not None and last.valid.end == version.valid.start and last.fact == version.fact:
                periods[-1] = Period(last.fact, Interval(last.valid.start, version.valid.end))
            else:
                periods.append(Period(version.fact, version.valid))
        return periods

    def gaps(self, within: Interval | None = None) -> list[Interval]:
        """The stretches of valid time within ``within`` in which the fact didn't hold. Without ``within``,
        those between the first version's start and the last version's end."""
        if within is None:
            if not self._versions:
                return []
            within = Interval(self._versions[0].valid.start, self._versions[-1].valid.end)
        start, end = utc_instant(within.start, "within.start"), optional_utc_instant(within.end, "within.end")
        found, cursor = [], start
        for version in self._versions:
            if end is not None and version.valid.start >= end:
                break
            if version.valid.start > cursor:
                found.append(Interval(cursor, version.valid.start))
            if version.valid.end is None:
                return found
            cursor = max(cursor, version.valid.end)
        if end is None or cursor < end:
            found.append(Interval(cursor, end))
        return found

    def to_rows(self) -> list[dict[str, Any]]:
        """One flat dict per version: each field's value, then ``valid_from``, ``valid_to``,
        ``system_from`` and ``system_to``. Role players stay ``Ref``s; open ends are None."""
        rows = []
        for version in self._versions:
            times = (version.valid.start, version.valid.end, version.system.start, version.system.end)
            rows.append({**{name: getattr(version.fact, name) for name in type(version.fact).fields()},
                         **dict(zip(TIME_COLUMNS, times, strict=True))})
        return rows

    def to_pandas(self) -> pandas.DataFrame:
        """:meth:`to_rows` as a DataFrame. The four time columns are UTC timestamps, with ``NaT`` for an
        open end. Needs pandas: ``pip install 'bitemporal[pandas]'``."""
        try:
            import pandas
        except ImportError:
            raise ImportError("Timeline.to_pandas() needs pandas: pip install 'bitemporal[pandas]'") from None
        frame = pandas.DataFrame(self.to_rows(), columns=self._columns())
        for column in TIME_COLUMNS:
            frame[column] = pandas.to_datetime(frame[column], utc=True)
        return frame

    def _columns(self) -> list[str]:
        """Each field's name, then the time columns. An empty timeline has only the time columns."""
        fields = list(type(self._versions[0].fact).fields()) if self._versions else []
        return [*fields, *TIME_COLUMNS]


class TimelineHandle(Generic[FactT]):
    """All the versions of one fact: those that share one identity."""

    def __init__(self, context: Context, timeline: TimelineKey[FactT]):
        self._ctx = context
        self._timeline = timeline

    @property
    def fact_type(self) -> type[FactT]:
        return self._timeline.fact_type

    @property
    def identity(self) -> dict[str, Any]:
        return dict(self._timeline.identity)

    def __repr__(self) -> str:
        return f"TimelineHandle({self._timeline!r})"

    # ------------------------------------------------------------------ writes, each in a transaction of its own

    def put(self, *, valid_from: datetime, valid_to: ValidTo = UNTIL_NEXT_CHANGE,
            **content: Any) -> WriteResult:
        """Replace over ``[valid_from, valid_to)``, committed at once. See :meth:`TimelineWriter.put`."""
        with Transaction(self._ctx) as tx:
            return self._writer(tx).put(valid_from=valid_from, valid_to=valid_to, **content)

    def patch(self, *, valid_from: datetime, valid_to: ValidTo = UNTIL_NEXT_CHANGE,
              on_gap: OnGap = "error", **delta: Any) -> WriteResult:
        """Patch over ``[valid_from, valid_to)``, committed at once. See :meth:`TimelineWriter.patch`."""
        with Transaction(self._ctx) as tx:
            return self._writer(tx).patch(valid_from=valid_from, valid_to=valid_to, on_gap=on_gap, **delta)

    def end(self, at: datetime) -> WriteResult:
        """End the fact at ``at``, committed at once. See :meth:`TimelineWriter.end`."""
        with Transaction(self._ctx) as tx:
            return self._writer(tx).end(at)

    def retract(self, *, valid_from: datetime | None = None, valid_to: datetime | None = None) -> WriteResult:
        """Retract over ``[valid_from, valid_to)``, committed at once. See :meth:`TimelineWriter.retract`."""
        with Transaction(self._ctx) as tx:
            return self._writer(tx).retract(valid_from=valid_from, valid_to=valid_to)

    def _writer(self, tx: Transaction) -> TimelineWriter[FactT]:
        return tx.timeline(self.fact_type, **self._timeline.identity)

    # ------------------------------------------------------------------ reads

    def get(self, *, valid_at: datetime, known_at: datetime | None = None) -> Version[FactT] | None:
        """The version that held at ``valid_at``, as believed now (or at ``known_at``)."""
        valid_instant = utc_instant(valid_at, "valid_at")
        versions = self._read(_queries.holds_pattern(valid_instant, optional_utc_instant(known_at, "known_at")))
        if len(versions) > 1:
            raise OverlapError(f"{len(versions)} versions hold at {valid_instant.isoformat()}; "
                               f"the timeline is corrupt")
        return versions[0] if versions else None

    def history(self, *, known_at: datetime | None = None) -> Timeline[FactT]:
        """The valid-time timeline as believed now (or at ``known_at``), in valid-time order."""
        known = optional_utc_instant(known_at, "known_at")
        return Timeline(self._read(_queries.believed_pattern(known)))

    def believed_since(self, *, valid_at: datetime, known_at: datetime | None = None) -> datetime | None:
        """When what is believed now (or was believed at ``known_at``) about ``valid_at`` was first recorded,
        and believed without a break since: None if the fact didn't hold then. This can be earlier than the
        holding version's own system start, because a write re-records the unchanged parts of the versions
        it splits."""
        return belief_start(self._read(), utc_instant(valid_at, "valid_at"),
                            optional_utc_instant(known_at, "known_at"))

    def audit(self) -> list[Version[FactT]]:
        """Every version ever recorded, superseded ones included, in order of system time then valid time."""
        return sorted(self._read(), key=lambda version: (version.system.start, version.valid.start))

    def _read(self, *filter_patterns: str) -> list[Version[FactT]]:
        return read_versions(self._ctx, [self.fact_type], [_queries.timeline_pattern(self._timeline), *filter_patterns])


def belief_start(versions: Iterable[Version[Any]], valid_at: datetime, known_at: datetime | None) -> datetime | None:
    """From all of a timeline's versions: when the belief at ``known_at`` (or now) about ``valid_at`` began.
    Starting from the version believed then, step back through each version it replaced at the instant it
    was recorded, while that version held at ``valid_at`` with the same content."""
    holding = [version for version in versions if version.valid.contains(valid_at)]
    believed = [version for version in holding
                if (version.is_current if known_at is None else version.system.contains(known_at))]
    if not believed:
        return None
    # The current versions of one timeline never overlap, so at most one version holding at valid_at was
    # superseded at any one system time.
    superseded_at = {version.system.end: version for version in holding if version.system.end is not None}
    since = believed[0]
    while (earlier := superseded_at.get(since.system.start)) is not None and earlier.fact == since.fact:
        since = earlier
    return since.system.start
