"""Timelines: all the versions of one fact.

:class:`TimelineTransaction` reads and writes one timeline inside a transaction it is given and never
commits, so several changes can later share one transaction (design §4.5). :class:`TimelineHandle` is
the public handle, which opens a transaction per call.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Generic, overload

from typedb.driver import ConceptRow, Transaction, TransactionType

from . import _driver, queries
from ._context import Context
from .errors import ClockSkewError, ConcurrentWriteError, EntityNotFoundError, InvalidFactError, OverlapError
from .fields import Cardinality, FieldInfo
from .interval import UNTIL_NEXT_CHANGE, Interval, UntilNextChange, ValidTo
from .model import Model
from .records import Content, F, Ref, TimelineKey, coerce_content, stored_value
from .results import Version, WriteResult
from .splice import (
    Change,
    NewVersion,
    OnGap,
    Patch,
    Replace,
    Retract,
    StoredVersion,
    WritePlan,
    plan_splice,
    resolve_window,
)
from .values import utc_instant


class _Unset:
    def __repr__(self) -> str:
        return "UNSET"


UNSET = _Unset()
"""Patch value that clears an optional field."""


# --------------------------------------------------------------------------- the versions of a timeline

class Timeline(Sequence[Version[F]]):
    """A timeline's versions as believed at one system time, in valid-time order. What ``history()`` returns.

    The versions don't overlap in valid time, so at any instant at most one of them holds.
    """

    def __init__(self, versions: Iterable[Version[F]]):
        self._versions = tuple(sorted(versions, key=lambda version: version.valid.start))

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

    def at(self, instant: datetime) -> Version[F] | None:
        """The version that holds at valid time ``instant``, or None if the fact didn't hold then."""
        instant = utc_instant(instant, "instant")
        for version in self._versions:
            if version.valid.contains(instant):
                return version
        return None

    def to_rows(self) -> list[dict[str, Any]]:
        """One flat dict per version: each field's value, then ``valid_from``, ``valid_to``,
        ``system_from`` and ``system_to``. Role players stay ``Ref``s; open ends are None."""
        rows = []
        for version in self._versions:
            rows.append({**{name: getattr(version.fact, name) for name in type(version.fact).fields()},
                         "valid_from": version.valid.start, "valid_to": version.valid.end,
                         "system_from": version.system.start, "system_to": version.system.end})
        return rows


# --------------------------------------------------------------------------- inside a transaction

@dataclass
class _VersionValues:
    """Everything read about one version, gathered from the rows it came back in."""
    attributes_by_label: defaultdict[str, set[Any]] = field(default_factory=lambda: defaultdict(set))
    players_by_field: defaultdict[str, set[Ref[Any]]] = field(default_factory=lambda: defaultdict(set))

    def field_value(self, fact_field: FieldInfo) -> Any:
        if fact_field.is_role:
            return stored_value(fact_field, sorted(self.players_by_field[fact_field.python_name], key=repr))
        return stored_value(fact_field, sorted(self.attributes_by_label[fact_field.label]))

    def start(self, label: str) -> datetime:
        return next(iter(self.attributes_by_label[label]))

    def end(self, label: str) -> datetime | None:
        return next(iter(self.attributes_by_label[label]), None)


class TimelineTransaction:
    """One timeline, read and written inside a transaction that the caller commits."""

    def __init__(self, tx: Transaction, model: Model, timeline: TimelineKey):
        self._tx = tx
        self._model = model
        self._timeline = timeline
        self._fact_type = timeline.fact_type
        self._roles_by_label = {f"{self._fact_type.__label__}:{fact_field.label}": fact_field
                                for fact_field in self._fact_type.fields().values() if fact_field.is_role}

    # ------------------------------------------------------------------ reading

    def read_versions(self, filter_pattern: str = "") -> list[Version[Any]]:
        """The versions that pass ``filter_pattern`` (a TypeQL pattern on ``$v``), in no particular order."""
        query = queries.read_versions_query(self._timeline, self._model.key_labels(self._fact_type), filter_pattern)
        values_by_iid: defaultdict[str, _VersionValues] = defaultdict(_VersionValues)
        for row in self._rows(query):
            values = values_by_iid[row.get("v").get_iid()]
            attribute = row.get("a")
            if attribute is not None:
                values.attributes_by_label[attribute.get_type().get_label()].add(
                    _driver.from_driver_value(attribute.get_value()))
            player = self._declared_player(row)
            if player is not None:
                field_name, ref = player
                values.players_by_field[field_name].add(ref)
        return [self._version(iid, values) for iid, values in values_by_iid.items()]

    def _declared_player(self, row: ConceptRow) -> tuple[str, Ref[Any]] | None:
        """The row's role player as (field name, reference), if it plays one of the fact's declared roles."""
        role = row.get("r")
        fact_field = None if role is None else self._roles_by_label.get(role.get_label())
        if fact_field is None:
            return None
        player_type = self._model.entity_type(row.get("pt").get_label())
        key = row.get("k")
        if key.get_type().get_label() != player_type.key_field().label:
            return None  # another entity type's key attribute, owned by this player as a plain attribute
        return fact_field.python_name, Ref(player_type, _driver.from_driver_value(key.get_value()))

    def _version(self, iid: str, values: _VersionValues) -> Version[Any]:
        content = {name: values.field_value(fact_field) for name, fact_field in self._fact_type.fields().items()}
        return Version(self._fact_type(**content),
                       Interval(values.start("valid-from"), values.end("valid-to")),
                       Interval(values.start("system-from"), values.end("system-to")), iid)

    def latest_system_time(self) -> datetime | None:
        """The latest system time recorded on the timeline, or None if it has no versions."""
        for row in self._rows(queries.latest_system_time_query(self._timeline)):
            latest = row.get("m")
            if latest is not None:
                return _driver.from_driver_value(latest.try_get_value())
        return None

    # ------------------------------------------------------------------ writing

    def apply_change(self, change: Change, valid_from: datetime | None, valid_to: ValidTo,
                     now: datetime) -> WriteResult:
        """Write one change at system time ``now`` (design §4.2), without committing."""
        self._check_clock(now)
        current = [StoredVersion(version.iid, version.fact.content(), version.valid)
                   for version in self.read_versions(queries.current_pattern())]
        window = resolve_window(current, valid_from, valid_to)
        plan = WritePlan() if window is None else plan_splice(current, change, window)
        if plan.is_empty:
            return WriteResult(now, 0, 0)
        self._validate_new_versions(plan.inserts)
        self._write(plan, now)
        self._check_no_overlaps()
        return WriteResult(now, len(plan.closes), len(plan.inserts))

    def _check_clock(self, now: datetime) -> None:
        latest = self.latest_system_time()
        if latest is not None and now <= latest:
            raise ClockSkewError(f"system time {now.isoformat()} is not after this timeline's latest system time "
                                 f"{latest.isoformat()}")

    def _validate_new_versions(self, new_versions: Sequence[NewVersion]) -> None:
        for version in new_versions:
            fact = self._fact_type(**self._timeline.subjects, **version.content)
            for ref in fact.referenced_entities():
                self._model.check_entity(ref.type)

    def _write(self, plan: WritePlan, now: datetime) -> None:
        query, refs = queries.splice_query(self._timeline, plan.closes, plan.inserts, now)
        if not self._rows(query):
            self._raise_missing_entity(refs)

    def _raise_missing_entity(self, refs: Sequence[Ref[Any]]) -> None:
        for ref in refs:
            if not self._rows(queries.entity_exists_query(ref)):
                raise EntityNotFoundError(f"{ref!r} does not exist")
        raise ConcurrentWriteError("a version being superseded changed during the write; re-run it")

    def _check_no_overlaps(self) -> None:
        if self._rows(queries.overlapping_versions_query(self._timeline)):
            raise OverlapError(f"the write would leave overlapping current versions of {self._timeline!r}")

    def _rows(self, query: str) -> list[ConceptRow]:
        return list(self._tx.query(query).resolve().as_concept_rows())


# --------------------------------------------------------------------------- the public handle

class TimelineHandle(Generic[F]):
    """All the versions of one fact that share the same subjects."""

    def __init__(self, context: Context, timeline: TimelineKey):
        self._ctx = context
        self._timeline = timeline

    @property
    def fact_type(self) -> type[F]:
        return self._timeline.fact_type  # type: ignore[return-value]

    @property
    def subjects(self) -> dict[str, Ref[Any]]:
        return dict(self._timeline.subjects)

    def __repr__(self) -> str:
        return f"TimelineHandle({self._timeline!r})"

    # ------------------------------------------------------------------ writes

    def put(self, *, valid_from: datetime, valid_to: datetime | UntilNextChange | None = UNTIL_NEXT_CHANGE,
            **content: Any) -> WriteResult:
        """Replace: over ``[valid_from, valid_to)`` the fact's content becomes ``content``.

        ``valid_to`` defaults to ``UNTIL_NEXT_CHANGE``: the end of the version covering ``valid_from``.
        Pass ``valid_to=None`` to mean "from ``valid_from`` onwards, overriding everything later".
        """
        values = coerce_content(self.fact_type, content, partial=False)
        return self._write(Replace(values), valid_from, valid_to)

    def patch(self, *, valid_from: datetime, valid_to: datetime | UntilNextChange | None = UNTIL_NEXT_CHANGE,
              on_gap: OnGap = "error", **delta: Any) -> WriteResult:
        """Patch: every version overlapping ``[valid_from, valid_to)`` gets ``delta`` applied.

        Pass ``UNSET`` (or ``None``) to clear an optional field, or a list field. Patching valid time
        that no version covers raises :class:`GapError`, unless ``on_gap="skip"``.
        """
        if not delta:
            raise InvalidFactError("patch needs at least one field to change")
        values = coerce_content(self.fact_type, self._resolve_clears(delta), partial=True)
        return self._write(Patch(values, on_gap), valid_from, valid_to)

    def _resolve_clears(self, delta: Content) -> dict[str, Any]:
        """Replace ``UNSET`` and ``None`` with the field's empty value: None, or an empty list."""
        fields = self.fact_type.content_fields()
        return {name: _empty_value(fields[name]) if name in fields and (value is UNSET or value is None) else value
                for name, value in delta.items()}

    def end(self, at: datetime) -> WriteResult:
        """End the fact at ``at``: retract it over ``[at, ∞)``. ``at`` is the first instant it no longer holds."""
        return self.retract(valid_from=at, valid_to=None)

    def retract(self, *, valid_from: datetime | None = None, valid_to: datetime | None = None) -> WriteResult:
        """Retract: the timeline says nothing over ``[valid_from, valid_to)``.

        With no arguments, retract everything (e.g. a fact recorded against the wrong subject).
        ``valid_to`` can't be given without ``valid_from``.
        """
        if valid_from is None and valid_to is not None:
            raise InvalidFactError("valid_to needs a valid_from; with neither, the whole timeline is retracted")
        return self._write(Retract(), valid_from, valid_to)

    def _write(self, change: Change, valid_from: datetime | None,
               valid_to: datetime | UntilNextChange | None) -> WriteResult:
        start = None if valid_from is None else utc_instant(valid_from, "valid_from")
        end = self._valid_to_instant(valid_to)
        now = self._ctx.now()
        with self._ctx.transaction(TransactionType.WRITE) as tx:
            result = TimelineTransaction(tx, self._ctx.model, self._timeline).apply_change(change, start, end, now)
            if result.superseded or result.asserted:
                _driver.commit(tx)
        return result

    def _valid_to_instant(self, valid_to: datetime | UntilNextChange | None) -> ValidTo:
        if valid_to is None or isinstance(valid_to, UntilNextChange):
            return valid_to
        return utc_instant(valid_to, "valid_to")

    # ------------------------------------------------------------------ reads

    def get(self, *, valid_at: datetime, known_at: datetime | None = None) -> Version[F] | None:
        """The version that held at ``valid_at``, as believed now (or at ``known_at``)."""
        valid_instant = utc_instant(valid_at, "valid_at")
        if known_at is None:
            holds = queries.holds_at_pattern(valid_instant)
        else:
            holds = queries.holds_as_of_pattern(valid_instant, utc_instant(known_at, "known_at"))
        versions = self._read(holds)
        if len(versions) > 1:
            raise OverlapError(f"{len(versions)} versions hold at {valid_at}; the timeline is corrupt")
        return versions[0] if versions else None

    def history(self, *, known_at: datetime | None = None) -> Timeline[F]:
        """The valid-time timeline as believed now (or at ``known_at``), in valid-time order."""
        if known_at is None:
            believed = queries.current_pattern()
        else:
            believed = queries.believed_at_pattern(utc_instant(known_at, "known_at"))
        return Timeline(self._read(believed))

    def audit(self) -> list[Version[F]]:
        """Every version ever recorded, superseded ones included, in order of system time then valid time."""
        return sorted(self._read(), key=lambda version: (version.system.start, version.valid.start))

    def _read(self, filter_pattern: str = "") -> list[Version[F]]:
        with self._ctx.transaction(TransactionType.READ) as tx:
            return TimelineTransaction(tx, self._ctx.model, self._timeline).read_versions(filter_pattern)


def _empty_value(fact_field: FieldInfo) -> Any:
    return () if fact_field.cardinality is Cardinality.MANY else None
