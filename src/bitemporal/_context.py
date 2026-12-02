"""What a fact base and its timelines share: the connection, the model, the clock and time handling."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime

from typedb.driver import Driver, Transaction, TransactionType

from . import _driver
from .clock import Clock
from .model import Model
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

    def now(self) -> datetime:
        return utc_instant(self.clock.now(), "the clock's time")
