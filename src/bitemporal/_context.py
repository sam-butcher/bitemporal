"""What a fact base and its timelines share: the connection, the model, the clock and time handling."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from typedb.driver import Driver, Transaction, TransactionType

from . import _driver
from .clock import Clock
from .model import Model
from .records import Fact, TimelineKey, coerce_subjects
from .values import utc_instant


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

    def timeline_key(self, fact_type: type[Fact] | str, subjects: Mapping[str, Any]) -> TimelineKey[Any]:
        """Identify a timeline of one of the model's fact types, checking its subjects."""
        fact_class = self.model.fact_type(fact_type)
        refs = coerce_subjects(fact_class, subjects)
        for ref in refs.values():
            self.model.check_entity(ref.type)
        return TimelineKey(fact_class, refs)

    def now(self) -> datetime:
        return utc_instant(self.clock.now(), "the clock's time")
