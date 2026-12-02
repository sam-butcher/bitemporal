"""What a fact base and its timelines share: the connection, the model, the clock and time handling."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone

from typedb.driver import Driver, Transaction, TransactionType

from . import _driver
from .clock import Clock
from .errors import InvalidFactError
from .model import Model
from .values import require_aware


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

    def instant(self, value: datetime, what: str = "time") -> datetime:
        """Normalise a user-supplied time to a UTC instant. Only timezone-aware datetimes are accepted."""
        if not isinstance(value, datetime):
            raise InvalidFactError(f"{what} must be a timezone-aware datetime, got {value!r}")
        return require_aware(value, what).astimezone(timezone.utc)

    def now(self) -> datetime:
        return self.instant(self.clock.now(), "the clock's time")
