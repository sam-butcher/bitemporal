"""The fact base: connecting, migrating, entities, and the entry points to timelines."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any, Literal, overload

from typedb.driver import (
    Credentials,
    Driver,
    DriverOptions,
    DriverTlsConfig,
    TransactionType,
    TypeDB,
)

from . import _driver, _searching
from ._checks import Violation, check_database
from ._clock import Clock, SystemClock
from ._context import Context
from ._entities import read_entity
from ._filters import Condition
from ._interval import Interval
from ._model import Model
from ._records import Entity, Fact, FactT, Ref
from ._results import BeliefChange, Revision, Version
from ._schema import FUNCTION_NAMES, full_schema, wanted_schema
from ._schema.definitions import SchemaDefinitions, parse_schema
from ._schema.migration import SchemaChange, plan_migration
from ._timeline import TimelineHandle
from ._transaction import Transaction
from ._values import utc_instant

QueryMode = Literal["read", "write", "schema"]
"""The kind of transaction a raw query runs in. Write and schema queries are committed."""

_TRANSACTION_TYPES = {"read": TransactionType.READ, "write": TransactionType.WRITE, "schema": TransactionType.SCHEMA}


def open_driver(address: str, *, username: str, password: str, tls: bool = False) -> Driver:
    """Open a TypeDB driver, for sharing one connection between fact bases or with other code.

    The caller owns it: pass it to ``FactBase(driver, ...)``, and close it with ``driver.close()``.
    With ``tls=True`` the connection is encrypted and the server's certificate is checked against
    the system's trusted certificates.
    """
    tls_config = DriverTlsConfig.enabled_with_native_root_ca() if tls else DriverTlsConfig.disabled()
    return TypeDB.driver(address, Credentials(username, password), DriverOptions(tls_config))


class FactBase:
    """A TypeDB database holding bitemporal facts for one model.

    ``FactBase(driver, ...)`` uses a driver the caller opened (see :func:`open_driver`) and never
    closes it. :meth:`connect` opens a driver of its own, which :meth:`close` closes.
    """

    def __init__(self, driver: Driver, database: str, model: Model | Iterable[type], *,
                 clock: Clock | None = None):
        self._ctx = Context(driver, database, model if isinstance(model, Model) else Model(model),
                            clock or SystemClock())
        self._owns_driver = False

    @classmethod
    def connect(cls, address: str, *, database: str, model: Model | Iterable[type], username: str, password: str,
                tls: bool = False, clock: Clock | None = None) -> FactBase:
        fb = cls(open_driver(address, username=username, password=password, tls=tls), database, model, clock=clock)
        fb._owns_driver = True
        return fb

    @property
    def driver(self) -> Driver:
        """The underlying TypeDB driver, for anything the library doesn't cover."""
        return self._ctx.driver

    @property
    def database(self) -> str:
        return self._ctx.database

    @property
    def model(self) -> Model:
        return self._ctx.model

    @property
    def clock(self) -> Clock:
        return self._ctx.clock

    def close(self) -> None:
        if self._owns_driver:
            self._ctx.driver.close()

    def __enter__(self) -> FactBase:
        return self

    def __exit__(self, *exc: object) -> None:
        """Leaving a ``with`` block calls :meth:`close`."""
        self.close()

    # ------------------------------------------------------------------ schema

    def schema(self) -> str:
        """The full TypeQL schema the library defines for this model."""
        return full_schema(self.model)

    def migrate(self, *, allow_destructive: bool = False, dry_run: bool = False) -> list[SchemaChange]:
        """Bring the database's schema in line with the model, creating the database if needed. Safe to
        run repeatedly. Returns the schema changes, which ``dry_run=True`` only plans.

        The model's types and the library's own types and functions are compared with the database's;
        other types and functions are never touched. The changes are made in one transaction. If any is
        destructive, meaning it could invalidate existing data, :class:`DestructiveChangeError` lists them
        all and nothing is changed, unless ``allow_destructive=True``. TypeDB still refuses a change that
        existing data violates.
        """
        exists = self.driver.databases.contains(self.database)
        live = parse_schema(_driver.schema(self.driver, self.database)) if exists else SchemaDefinitions()
        plan = plan_migration(live, wanted_schema(self.model, live.types), FUNCTION_NAMES)
        if dry_run:
            return list(plan.changes)
        plan.check_allowed(allow_destructive)
        if not exists:
            self.driver.databases.create(self.database)
        if plan.changes:
            with self._ctx.transaction(TransactionType.SCHEMA) as tx:
                for query in plan.queries():
                    tx.query(query).resolve()
                tx.commit()
        return list(plan.changes)

    def _fact_type(self, label: str) -> type[Fact]:
        """The fact type with TypeQL label ``label``, for :meth:`Fact.from_schema`."""
        return self._ctx.fact_type(label)

    # ------------------------------------------------------------------ entities

    def insert(self, entity: Entity) -> Ref[Any]:
        """Insert a (non-temporal) entity. Returns a reference to it. See :meth:`Transaction.insert`."""
        with self.transaction() as tx:
            return tx.insert(entity)

    def update(self, entity: Entity) -> Ref[Any]:
        """Overwrite an entity's attributes with ``entity``'s, found by its key. See :meth:`Transaction.update`."""
        with self.transaction() as tx:
            return tx.update(entity)

    def load(self, ref: Ref[Any]) -> Entity:
        """Fetch an entity's attributes."""
        return read_entity(self._ctx, ref)

    # ------------------------------------------------------------------ facts

    @overload
    def timeline(self, fact_type: type[FactT], **identity: Any) -> TimelineHandle[FactT]: ...
    @overload
    def timeline(self, fact_type: str, **identity: Any) -> TimelineHandle[Fact]: ...
    def timeline(self, fact_type: type[Fact] | str, **identity: Any) -> TimelineHandle[Any]:
        """A handle on one fact's timeline, given its identity: ``employee=alex``."""
        return TimelineHandle(self._ctx, self._ctx.timeline_key(fact_type, identity))

    @overload
    def timelines(self, fact_type: type[FactT]) -> list[TimelineHandle[FactT]]: ...
    @overload
    def timelines(self, fact_type: str) -> list[TimelineHandle[Fact]]: ...
    def timelines(self, fact_type: type[Fact] | str) -> list[TimelineHandle[Any]]:
        """A handle on every timeline of ``fact_type`` that has ever had a version, retracted ones included,
        sorted by identity."""
        return [TimelineHandle(self._ctx, timeline)
                for timeline in _searching.timelines(self._ctx, self._ctx.fact_type(fact_type))]

    def transaction(self) -> Transaction:
        """Several writes with one system time and one commit: ``with fb.transaction() as tx: ...``."""
        return Transaction(self._ctx)

    @overload
    def get(self, fact_type: type[FactT], *, valid_at: datetime,
            known_at: datetime | None = None, **identity: Any) -> Version[FactT] | None: ...
    @overload
    def get(self, fact_type: str, *, valid_at: datetime,
            known_at: datetime | None = None, **identity: Any) -> Version[Fact] | None: ...
    def get(self, fact_type: type[Fact] | str, *, valid_at: datetime,
            known_at: datetime | None = None, **identity: Any) -> Version[Any] | None:
        """Shorthand for ``timeline(fact_type, **identity).get(valid_at=..., known_at=...)``."""
        return self.timeline(fact_type, **identity).get(valid_at=valid_at, known_at=known_at)

    # ------------------------------------------------------------------ reads across timelines

    @overload
    def find(self, fact_type: type[FactT], *, valid_at: datetime | None = None, valid_during: Interval | None = None,
             known_at: datetime | None = None, where: Condition | None = None, match: str | None = None,
             **filters: Any) -> list[Version[FactT]]: ...
    @overload
    def find(self, fact_type: str, *, valid_at: datetime | None = None, valid_during: Interval | None = None,
             known_at: datetime | None = None, where: Condition | None = None, match: str | None = None,
             **filters: Any) -> list[Version[Fact]]: ...
    def find(self, fact_type: type[Fact] | str, *, valid_at: datetime | None = None,
             valid_during: Interval | None = None, known_at: datetime | None = None, where: Condition | None = None,
             match: str | None = None, **filters: Any) -> list[Version[Any]]:
        """The facts that hold at ``valid_at``, as believed now (or at ``known_at``), that pass every filter.
        With ``valid_during=Interval(a, b)`` instead, every version whose valid time overlaps ``[a, b)``, so a
        timeline can have several.

        ``**filters`` match a field's value: an entity or ``Ref`` for a role (identifying ones included), a value
        for an attribute, or one element for a sequence field. ``where=`` compares attributes:
        ``where=(F.daily_rate > 200) & (F.note == "x")``. ``match=`` is a raw TypeQL pattern in which
        ``$f`` is the fact: ``match='$f links (employer: $c); $c has name "Acme";'``.
        """
        return _searching.find(self._ctx, self._ctx.fact_type(fact_type), valid_at=valid_at,
                              valid_during=valid_during, known_at=known_at, filters=filters, where=where, match=match)

    def snapshot(self, *, valid_at: datetime, known_at: datetime | None = None) -> Snapshot:
        """One point on both axes for every fact read through it. ``known_at`` defaults to the clock's
        time now, fixed when the snapshot is made, so later writes never change what it reads."""
        known = self._ctx.now() if known_at is None else utc_instant(known_at, "known_at")
        return Snapshot(self._ctx, utc_instant(valid_at, "valid_at"), known)

    @overload
    def diff(self, fact_type: type[FactT], *, valid_at: datetime,
             known_at: tuple[datetime, datetime | None]) -> list[BeliefChange[FactT]]: ...
    @overload
    def diff(self, fact_type: str, *, valid_at: datetime,
             known_at: tuple[datetime, datetime | None]) -> list[BeliefChange[Fact]]: ...
    def diff(self, fact_type: type[Fact] | str, *, valid_at: datetime,
             known_at: tuple[datetime, datetime | None]) -> list[BeliefChange[Any]]:
        """Reconciliation: for each timeline whose fact at ``valid_at`` was believed differently at
        ``known_at=(then, now)`` (``now=None`` meaning now), the ``(then, now)`` pair of versions, either
        of which may be None."""
        then, now = known_at
        return _searching.diff(self._ctx, self._ctx.fact_type(fact_type), valid_at=valid_at, then=then, now=now)

    def changes(self, *, system_at: datetime) -> Revision:
        """Audit: every version, of every fact type, closed or opened at exactly ``system_at``."""
        return _searching.changes(self._ctx, system_at)

    def revisions(self, *, since: datetime | None = None, until: datetime | None = None) -> list[Revision]:
        """Audit log: a :class:`Revision` for each system time in ``[since, until)`` at which a version of one of
        the model's fact types was opened or closed, in time order. Leave out a bound for no bound."""
        return _searching.revisions(self._ctx, since, until)

    def facts_about(self, entity: Entity | Ref[Any], *, known_at: datetime | None = None) -> list[Version[Any]]:
        """Every version believed now (or at ``known_at``) of every fact the entity plays a role in."""
        return _searching.facts_about(self._ctx, entity, known_at=known_at)

    # ------------------------------------------------------------------ enforcement

    def check(self) -> list[Violation]:
        """Every violation of the bitemporal invariants in the database, for data that raw writes may
        have broken. Empty when the database is consistent. Also available as ``bitemporal check``."""
        return check_database(self.driver, self.database)

    # ------------------------------------------------------------------ escape hatch

    def query(self, typeql: str, *, mode: QueryMode = "read") -> list[Any] | None:
        """Run raw TypeQL. Returns fetch documents, concept rows, or None for queries with no answer.

        The generated functions ``holds-as-of``, ``holds-at`` and ``overlapping-current-facts`` can be
        called from raw queries.
        """
        with self._ctx.transaction(_TRANSACTION_TYPES[mode]) as tx:
            answer = tx.query(typeql).resolve()
            result: list[Any] | None = None
            if answer.is_concept_documents():
                result = list(answer.as_concept_documents())
            elif answer.is_concept_rows():
                result = list(answer.as_concept_rows())
            if mode != "read":
                _driver.commit(tx)
        return result


class Snapshot:
    """One point on both axes, valid time and system time, for every fact read through it."""

    def __init__(self, context: Context, valid_at: datetime, known_at: datetime):
        self._ctx = context
        self._valid_at = valid_at
        self._known_at = known_at

    @property
    def valid_at(self) -> datetime:
        return self._valid_at

    @property
    def known_at(self) -> datetime:
        return self._known_at

    def __repr__(self) -> str:
        return f"Snapshot(valid_at={self._valid_at.isoformat()}, known_at={self._known_at.isoformat()})"

    @overload
    def get(self, fact_type: type[FactT], **identity: Any) -> Version[FactT] | None: ...
    @overload
    def get(self, fact_type: str, **identity: Any) -> Version[Fact] | None: ...
    def get(self, fact_type: type[Fact] | str, **identity: Any) -> Version[Any] | None:
        """The version of one timeline that held at the snapshot's point."""
        handle = TimelineHandle(self._ctx, self._ctx.timeline_key(fact_type, identity))
        return handle.get(valid_at=self._valid_at, known_at=self._known_at)

    @overload
    def find(self, fact_type: type[FactT], *, where: Condition | None = None, match: str | None = None,
             **filters: Any) -> list[Version[FactT]]: ...
    @overload
    def find(self, fact_type: str, *, where: Condition | None = None, match: str | None = None,
             **filters: Any) -> list[Version[Fact]]: ...
    def find(self, fact_type: type[Fact] | str, *, where: Condition | None = None, match: str | None = None,
             **filters: Any) -> list[Version[Any]]:
        """:meth:`FactBase.find` at the snapshot's point."""
        return _searching.find(self._ctx, self._ctx.fact_type(fact_type), valid_at=self._valid_at,
                              valid_during=None, known_at=self._known_at, filters=filters, where=where, match=match)

    def facts_about(self, entity: Entity | Ref[Any]) -> list[Version[Any]]:
        """The versions that hold at the snapshot's point of every fact the entity plays a role in."""
        return _searching.facts_about(self._ctx, entity, known_at=self._known_at, valid_at=self._valid_at)
