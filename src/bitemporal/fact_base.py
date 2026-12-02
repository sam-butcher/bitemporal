"""The fact base: connecting, migrating, entities, and the entry points to timelines."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from typedb.driver import (
    Credentials,
    Driver,
    DriverOptions,
    DriverTlsConfig,
    TransactionType,
    TypeDB,
    TypeDBDriverException,
)

from . import _driver, queries
from ._context import Context
from .clock import Clock, SystemClock
from .errors import EntityNotFoundError
from .fields import Cardinality
from .model import Model
from .records import Entity, F, Ref, coerce_subjects, to_ref
from .results import Version
from .schema import base_schema, domain_schema, full_schema, function_definitions
from .timeline import TimelineHandle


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
        with self._ctx.transaction(TransactionType.SCHEMA) as tx:
            tx.query(base_schema()).resolve()
            tx.query(domain_schema(self.model)).resolve()
            tx.commit()
        for definition in function_definitions().values():
            try:
                self._define(definition)
            except TypeDBDriverException as e:
                if not _driver.has_code(e, _driver.FUNCTION_EXISTS):
                    raise
                self._define(definition.replace("define", "redefine", 1))

    def _define(self, definition: str) -> None:
        with self._ctx.transaction(TransactionType.SCHEMA) as tx:
            tx.query(definition).resolve()
            tx.commit()

    # ------------------------------------------------------------------ entities

    def insert(self, entity: Entity) -> Ref[Any]:
        """Insert a (non-temporal) entity. Returns a reference to it."""
        self.model.check_entity(type(entity))
        with self._ctx.transaction(TransactionType.WRITE) as tx:
            tx.query(queries.entity_insert(entity)).resolve()
            _driver.commit(tx)
        return to_ref(entity)

    def load(self, ref: Ref[Any]) -> Entity:
        """Fetch an entity's attributes."""
        with self._ctx.transaction(TransactionType.READ) as tx:
            rows = list(tx.query(queries.entity_load(ref)).resolve().as_concept_rows())
        if not rows:
            raise EntityNotFoundError(f"{ref!r} does not exist")
        cls = self.model.entity_type(rows[0].get("t").get_label())
        by_label = {f.label: f for f in cls.fields().values()}
        values: dict[str, list[Any]] = defaultdict(list)
        for row in rows:
            attr = row.get("a")
            f = by_label.get(attr.get_type().get_label())
            if f is not None:
                values[f.python_name].append(_driver.from_driver_value(attr.get_value()))
        fields = cls.fields()
        return cls(**{n: (vs if fields[n].cardinality is Cardinality.MANY else vs[0]) for n, vs in values.items()})

    # ------------------------------------------------------------------ facts

    def timeline(self, fact_type: type[F] | str, **subjects: Any) -> TimelineHandle[F]:
        """A handle on one fact's timeline, identified by its subject role players."""
        ft = self.model.fact_type(fact_type)
        refs = coerce_subjects(ft, subjects)
        for ref in refs.values():
            self.model.check_entity(ref.type)
        return TimelineHandle(self._ctx, ft, refs)  # type: ignore[arg-type]  # ft is the F the caller named

    def get(self, fact_type: type[F] | str, *, valid_at: datetime,
            known_at: datetime | None = None, **subjects: Any) -> Version[F] | None:
        """Shorthand for ``timeline(fact_type, **subjects).get(valid_at=..., known_at=...)``."""
        return self.timeline(fact_type, **subjects).get(valid_at=valid_at, known_at=known_at)

    # ------------------------------------------------------------------ escape hatch

    def query(self, typeql: str, *, write: bool = False, schema: bool = False) -> list[Any] | None:
        """Run raw TypeQL. Returns fetch documents, concept rows, or None for queries with no answer.

        The generated functions ``holds-as-of``, ``holds-at`` and ``overlapping-current-facts`` can be
        called from raw queries.
        """
        if schema:
            ttype = TransactionType.SCHEMA
        elif write:
            ttype = TransactionType.WRITE
        else:
            ttype = TransactionType.READ
        with self._ctx.transaction(ttype) as tx:
            answer = tx.query(typeql).resolve()
            result: list[Any] | None = None
            if answer.is_concept_documents():
                result = list(answer.as_concept_documents())
            elif answer.is_concept_rows():
                result = list(answer.as_concept_rows())
            if write or schema:
                _driver.commit(tx)
        return result
