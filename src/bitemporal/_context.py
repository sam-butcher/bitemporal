"""What a fact base and its timelines share: the connection, the model, the clock and time handling."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from typedb.driver import Driver, Transaction, TransactionType

from . import _driver
from ._clock import Clock
from ._coercion import coerce_identity, referenced_entities
from ._model import Model
from ._records import Fact, TimelineKey
from ._schema.introspection import types_from_schema
from ._values import utc_instant


@dataclass
class Context:
    driver: Driver
    database: str
    model: Model
    clock: Clock

    @contextmanager
    def transaction(self, transaction_type: TransactionType) -> Iterator[Transaction]:
        with _driver.transaction(self.driver, self.database, transaction_type) as tx:
            yield tx

    def fact_type(self, which: type[Fact] | str) -> type[Fact]:
        """The model's fact type for a class or a TypeQL label. A label the model lacks is built from the
        database's schema, and the model grows to include it and the entity types its roles need."""
        if isinstance(which, str) and which not in self.model.facts:
            schema = _driver.type_schema(self.driver, self.database)
            self.model = self.model.with_types(types_from_schema(schema, which, self.model))
        return self.model.fact_type(which)

    def timeline_key(self, fact_type: type[Fact] | str, identity: Mapping[str, Any]) -> TimelineKey[Any]:
        """Identify a timeline of one of the model's fact types, checking its identity."""
        fact_class = self.fact_type(fact_type)
        values = coerce_identity(fact_class, identity)
        for ref in referenced_entities(fact_class, values):
            self.model.check_entity(ref.type)
        return TimelineKey(fact_class, values)

    def now(self) -> datetime:
        return utc_instant(self.clock.now(), "the clock's time")
