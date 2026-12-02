"""Timelines: reading and writing all the versions of one fact.

The functions here work inside a transaction they are given and never commit it, so several writes
can later share one transaction (design §4.5). :class:`TimelineHandle` is the public handle that opens a
transaction per call.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any, Generic, overload

from typedb.driver import Transaction, TransactionType

from . import _driver, queries
from ._context import Context
from .errors import ClockSkewError, ConcurrentWriteError, EntityNotFoundError, InvalidFactError, OverlapError
from .fields import Cardinality
from .interval import UNTIL_NEXT_CHANGE, Interval, UntilNextChange, ValidTo
from .model import Model
from .records import F, Fact, Ref, coerce_content
from .results import Version, WriteResult
from .splice import Change, OnGap, Patch, Replace, Retract, StoredVersion, plan_splice, resolve_window
from .values import require_aware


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



# --------------------------------------------------------------------------- inside a transaction

def read_versions(tx: Transaction, model: Model, fact_type: type[F], subjects: Mapping[str, Ref[Any]],
                  filters: str = "") -> list[Version[F]]:
    """The timeline's versions that pass ``filters`` (a TypeQL pattern on ``$v``), in no particular order."""
    rows = tx.query(queries.version_rows(fact_type, subjects, model.key_labels(fact_type), filters)).resolve()

    roles = {f"{fact_type.__label__}:{f.label}": f for f in fact_type.fields().values() if f.is_role}
    attrs: dict[str, dict[str, set[Any]]] = defaultdict(lambda: defaultdict(set))
    players: dict[str, dict[str, set[Ref[Any]]]] = defaultdict(lambda: defaultdict(set))
    for row in rows.as_concept_rows():  # one per (attribute, role player) pairing: collect into sets
        iid = row.get("v").get_iid()
        attr = row.get("a")
        if attr is not None:
            attrs[iid][attr.get_type().get_label()].add(_driver.from_driver_value(attr.get_value()))
        role = row.get("r")
        f = roles.get(role.get_label()) if role is not None else None
        if f is None:
            continue  # no player on this row, or e.g. the inherited `subject` role
        cls = model.entity_type(row.get("pt").get_label())
        key = row.get("k")
        if key.get_type().get_label() == cls.key_field().label:
            players[iid][f.python_name].add(Ref(cls, _driver.from_driver_value(key.get_value())))

    versions = []
    for iid, by_label in attrs.items():
        values: dict[str, Any] = {}
        for name, f in fact_type.fields().items():
            found = sorted(players[iid][name], key=repr) if f.is_role else sorted(by_label.get(f.label, set()))
            values[name] = found if f.cardinality is Cardinality.MANY else (found[0] if found else None)
        versions.append(Version(fact_type(**values), Interval(_one(by_label, "valid-from"), _one(by_label, "valid-to")),
                                Interval(_one(by_label, "system-from"), _one(by_label, "system-to")), iid))
    return versions


def _one(values: Mapping[str, set[Any]], label: str) -> Any:
    """The single value of a timestamp attribute, or None if the version doesn't have it."""
    found = values.get(label)
    return next(iter(found)) if found else None


def latest_system_time(tx: Transaction, fact_type: type[Fact], subjects: Mapping[str, Ref[Any]]) -> datetime | None:
    """The latest system time recorded on the timeline, or None if it has no versions."""
    for row in tx.query(queries.latest_system_time(fact_type, subjects)).resolve().as_concept_rows():
        m = row.get("m")
        if m is not None:
            return _driver.from_driver_value(m.try_get_value())
    return None


def apply_change(tx: Transaction, model: Model, fact_type: type[Fact], subjects: Mapping[str, Ref[Any]],
                 change: Change, valid_from: datetime | None, valid_to: ValidTo, now: datetime) -> WriteResult:
    """Resolve the window, plan the change and write it at system time ``now``, then check the
    timeline. Doesn't commit."""
    latest = latest_system_time(tx, fact_type, subjects)
    if latest is not None and now <= latest:
        raise ClockSkewError(f"system time {now.isoformat()} is not after this timeline's latest system time "
                             f"{latest.isoformat()}")
    current = read_versions(tx, model, fact_type, subjects, queries.current())
    stored = [StoredVersion(v.iid, v.fact.content(), v.valid) for v in current]
    window = resolve_window(stored, valid_from, valid_to)
    if window is None:
        return WriteResult(now, 0, 0)
    plan = plan_splice(stored, change, window)
    if plan.is_empty:
        return WriteResult(now, 0, 0)

    inserts = []
    for new in plan.inserts:
        fact = fact_type(**subjects, **new.content)  # validates the merged content
        for value in fact.content().values():
            for item in value if isinstance(value, tuple) else (value,):
                if isinstance(item, Ref):
                    model.check_entity(item.type)
        inserts.append((new.content, new.valid.start, new.valid.end))

    query, refs = queries.splice_query(fact_type, subjects, plan.closes, inserts, now)
    if not list(tx.query(query).resolve().as_concept_rows()):
        _raise_missing(tx, refs)
    if list(tx.query(queries.timeline_overlaps(fact_type, subjects)).resolve().as_concept_rows()):
        raise OverlapError(f"the write would leave overlapping current versions of {fact_type.__name__} "
                           f"{dict(subjects)}")
    return WriteResult(now, len(plan.closes), len(plan.inserts))


def _raise_missing(tx: Transaction, refs: list[Ref[Any]]) -> None:
    for ref in refs:
        if not list(tx.query(queries.entity_exists(ref)).resolve().as_concept_rows()):
            raise EntityNotFoundError(f"{ref!r} does not exist")
    raise ConcurrentWriteError("a version being superseded changed during the write; re-run it")


# --------------------------------------------------------------------------- the public handle

class TimelineHandle(Generic[F]):
    """All the versions of one fact that share the same subjects."""

    def __init__(self, context: Context, fact_type: type[F], subjects: Mapping[str, Ref[Any]]):
        self._ctx = context
        self.fact_type = fact_type
        self.subjects = dict(subjects)

    def __repr__(self) -> str:
        args = ", ".join(f"{k}={v!r}" for k, v in self.subjects.items())
        return f"TimelineHandle({self.fact_type.__name__}, {args})"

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
        fields = self.fact_type.content_fields()
        cleared = {n for n, v in delta.items() if v is UNSET or v is None}
        delta = {n: ((() if n in fields and fields[n].cardinality is Cardinality.MANY else None) if n in cleared else v)
                 for n, v in delta.items()}
        values = coerce_content(self.fact_type, delta, partial=True)
        return self._write(Patch(values, on_gap), valid_from, valid_to)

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
        start = None if valid_from is None else self._ctx.instant(valid_from, "valid_from")
        end: ValidTo
        if valid_to is None or isinstance(valid_to, UntilNextChange):
            end = valid_to
        else:
            end = self._ctx.instant(valid_to, "valid_to")
        now = self._ctx.now()
        with self._ctx.transaction(TransactionType.WRITE) as tx:
            result = apply_change(tx, self._ctx.model, self.fact_type, self.subjects, change, start, end, now)
            if result.superseded or result.asserted:
                _driver.commit(tx)
        return result

    # ------------------------------------------------------------------ reads

    def get(self, *, valid_at: datetime, known_at: datetime | None = None) -> Version[F] | None:
        """The version that held at ``valid_at``, as believed now (or at ``known_at``)."""
        vt = self._ctx.instant(valid_at, "valid_at")
        if known_at is None:
            pred = queries.holds_at(vt)
        else:
            pred = queries.holds_as_of(vt, self._ctx.instant(known_at, "known_at"))
        versions = self._read(pred)
        if len(versions) > 1:
            raise OverlapError(f"{len(versions)} versions hold at {valid_at}; the timeline is corrupt")
        return versions[0] if versions else None

    def history(self, *, known_at: datetime | None = None) -> Timeline[F]:
        """The valid-time timeline as believed now (or at ``known_at``), in valid-time order."""
        if known_at is None:
            pred = queries.current()
        else:
            pred = queries.believed_at(self._ctx.instant(known_at, "known_at"))
        return Timeline(self._read(pred))

    def audit(self) -> list[Version[F]]:
        """Every version ever recorded, superseded ones included, in order of system time then valid time."""
        return sorted(self._read(), key=lambda v: (v.system.start, v.valid.start))

    def _read(self, filters: str = "") -> list[Version[F]]:
        with self._ctx.transaction(TransactionType.READ) as tx:
            return read_versions(tx, self._ctx.model, self.fact_type, self.subjects, filters)
