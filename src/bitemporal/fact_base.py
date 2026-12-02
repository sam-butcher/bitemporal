"""The fact base: connecting, migrating, entities, and the entry points to timelines."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime
from typing import Any, Literal, overload

from typedb.driver import (
    ConceptRow,
    Credentials,
    Driver,
    DriverOptions,
    DriverTlsConfig,
    TransactionType,
    TypeDB,
    TypeDBDriverException,
)

from . import _driver, queries, searching
from ._context import Context
from .checks import Violation, check_database
from .clock import Clock, SystemClock
from .errors import EntityNotFoundError
from .filters import Condition
from .model import Model
from .records import Entity, Fact, FactT, Ref, stored_value, to_ref
from .results import BeliefChange, Revision, Version
from .schema import FUNCTION_NAMES, base_schema, define_function, domain_schema, full_schema, redefine_function
from .timeline import TimelineHandle
from .transaction import Transaction
from .values import utc_instant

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

    def migrate(self) -> None:
        """Create the database if needed and define the schema. Safe to run repeatedly.

        Only additive changes are supported: a destructive change fails in TypeDB.
        """
        if not self.driver.databases.contains(self.database):
            self.driver.databases.create(self.database)
        self._run_schema_queries(base_schema(), domain_schema(self.model))
        for name in FUNCTION_NAMES:
            self._define_or_redefine_function(name)

    def _define_or_redefine_function(self, name: str) -> None:
        try:
            self._run_schema_queries(define_function(name))
        except TypeDBDriverException as e:
            if not _driver.has_code(e, _driver.FUNCTION_EXISTS):
                raise
            self._run_schema_queries(redefine_function(name))

    def _run_schema_queries(self, *typeql: str) -> None:
        """Run the queries in one schema transaction and commit it."""
        with self._ctx.transaction(TransactionType.SCHEMA) as tx:
            for query in typeql:
                tx.query(query).resolve()
            tx.commit()

    # ------------------------------------------------------------------ entities

    def insert(self, entity: Entity) -> Ref[Any]:
        """Insert a (non-temporal) entity. Returns a reference to it."""
        self.model.check_entity(type(entity))
        with self._ctx.transaction(TransactionType.WRITE) as tx:
            tx.query(queries.insert_entity_query(entity)).resolve()
            _driver.commit(tx)
        return to_ref(entity)

    def load(self, ref: Ref[Any]) -> Entity:
        """Fetch an entity's attributes."""
        with self._ctx.transaction(TransactionType.READ) as tx:
            rows = list(tx.query(queries.load_entity_query(ref)).resolve().as_concept_rows())
        if not rows:
            raise EntityNotFoundError(f"{ref!r} does not exist")
        return self._entity_from_rows(rows)

    def _entity_from_rows(self, rows: list[ConceptRow]) -> Entity:
        entity_type = self.model.entity_type(rows[0].get("t").get_label())
        fields = entity_type.fields()
        fields_by_label = {field.label: field for field in fields.values()}
        values: dict[str, list[Any]] = defaultdict(list)
        for row in rows:
            attribute = row.get("a")
            field = fields_by_label.get(attribute.get_type().get_label())
            if field is not None:
                values[field.python_name].append(_driver.from_driver_value(attribute.get_value()))
        return entity_type(**{name: stored_value(fields[name], found) for name, found in values.items()})

    # ------------------------------------------------------------------ facts

    @overload
    def timeline(self, fact_type: type[FactT], **subjects: Any) -> TimelineHandle[FactT]: ...
    @overload
    def timeline(self, fact_type: str, **subjects: Any) -> TimelineHandle[Fact]: ...
    def timeline(self, fact_type: type[Fact] | str, **subjects: Any) -> TimelineHandle[Any]:
        """A handle on one fact's timeline, identified by its subject role players."""
        return TimelineHandle(self._ctx, self._ctx.timeline_key(fact_type, subjects))

    def transaction(self) -> Transaction:
        """Several writes with one system time and one commit: ``with fb.transaction() as tx: ...``."""
        return Transaction(self._ctx)

    @overload
    def get(self, fact_type: type[FactT], *, valid_at: datetime,
            known_at: datetime | None = None, **subjects: Any) -> Version[FactT] | None: ...
    @overload
    def get(self, fact_type: str, *, valid_at: datetime,
            known_at: datetime | None = None, **subjects: Any) -> Version[Fact] | None: ...
    def get(self, fact_type: type[Fact] | str, *, valid_at: datetime,
            known_at: datetime | None = None, **subjects: Any) -> Version[Any] | None:
        """Shorthand for ``timeline(fact_type, **subjects).get(valid_at=..., known_at=...)``."""
        return self.timeline(fact_type, **subjects).get(valid_at=valid_at, known_at=known_at)

    # ------------------------------------------------------------------ reads across timelines

    @overload
    def find(self, fact_type: type[FactT], *, valid_at: datetime, known_at: datetime | None = None,
             where: Condition | None = None, match: str | None = None,
             **filters: Any) -> list[Version[FactT]]: ...
    @overload
    def find(self, fact_type: str, *, valid_at: datetime, known_at: datetime | None = None,
             where: Condition | None = None, match: str | None = None, **filters: Any) -> list[Version[Fact]]: ...
    def find(self, fact_type: type[Fact] | str, *, valid_at: datetime, known_at: datetime | None = None,
             where: Condition | None = None, match: str | None = None, **filters: Any) -> list[Version[Any]]:
        """The facts that hold at ``valid_at``, as believed now (or at ``known_at``), that pass every filter.

        ``**filters`` match a field's value: an entity or ``Ref`` for a role (subjects included), a value
        for an attribute, or one element for a sequence field. ``where=`` compares attributes:
        ``where=(F.daily_rate > 200) & (F.note == "x")``. ``match=`` is a raw TypeQL pattern in which
        ``$f`` is the fact: ``match='$f links (employer: $c); $c has name "Acme";'``.
        """
        return searching.find(self._ctx, self.model.fact_type(fact_type), valid_at=valid_at, known_at=known_at,
                              filters=filters, where=where, match=match)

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
        return searching.diff(self._ctx, self.model.fact_type(fact_type), valid_at=valid_at, then=then, now=now)

    def changes(self, *, system_at: datetime) -> Revision:
        """Audit: every version, of every fact type, closed or opened at exactly ``system_at``."""
        return searching.changes(self._ctx, system_at)

    def facts_about(self, entity: Entity | Ref[Any], *, known_at: datetime | None = None) -> list[Version[Any]]:
        """Every version believed now (or at ``known_at``) of every fact the entity plays a role in."""
        return searching.facts_about(self._ctx, entity, known_at=known_at)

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
    def get(self, fact_type: type[FactT], **subjects: Any) -> Version[FactT] | None: ...
    @overload
    def get(self, fact_type: str, **subjects: Any) -> Version[Fact] | None: ...
    def get(self, fact_type: type[Fact] | str, **subjects: Any) -> Version[Any] | None:
        """The version of one timeline that held at the snapshot's point."""
        handle = TimelineHandle(self._ctx, self._ctx.timeline_key(fact_type, subjects))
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
        return searching.find(self._ctx, self._ctx.model.fact_type(fact_type), valid_at=self._valid_at,
                              known_at=self._known_at, filters=filters, where=where, match=match)

    def facts_about(self, entity: Entity | Ref[Any]) -> list[Version[Any]]:
        """The versions that hold at the snapshot's point of every fact the entity plays a role in."""
        return searching.facts_about(self._ctx, entity, known_at=self._known_at, valid_at=self._valid_at)
