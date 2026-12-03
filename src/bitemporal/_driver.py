"""Thin helpers over the TypeDB driver: transactions, commit errors and value decoding."""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timezone
from typing import Any

from typedb.driver import ConceptRow, Driver, Transaction, TransactionType, TypeDBDriverException

from ._errors import ConcurrentWriteError

# TypeDB error codes the library reacts to. The driver exposes them only inside the message text,
# e.g. "[STC2] Commit in database 'x' failed with isolation conflict: ...".
ISOLATION_CONFLICT = "STC2"

_CODE = re.compile(r"\[([A-Z]+[0-9]+)\]")


def _error_codes(error: BaseException) -> set[str]:
    """Every TypeDB error code in an exception's message."""
    return set(_CODE.findall(str(error)))


def has_code(error: BaseException, code: str) -> bool:
    return isinstance(error, TypeDBDriverException) and code in _error_codes(error)


@contextmanager
def transaction(driver: Driver, database: str, transaction_type: TransactionType) -> Iterator[Transaction]:
    """Open a transaction and make sure it is closed, committed or not."""
    tx = driver.transaction(database, transaction_type)
    try:
        yield tx
    finally:
        if tx.is_open():
            tx.close()


def rows(tx: Transaction, query: str) -> list[ConceptRow]:
    """Run a query that returns concept rows, and list them."""
    return list(tx.query(query).resolve().as_concept_rows())


def type_schema(driver: Driver, database: str) -> str:
    """The database's types as canonical ``define`` text, annotations included."""
    return driver.databases.get(database).type_schema()


def schema(driver: Driver, database: str) -> str:
    """The database's types and functions as canonical ``define`` text."""
    return driver.databases.get(database).schema()


def commit(tx: Transaction) -> None:
    """Commit, turning an isolation conflict into :class:`ConcurrentWriteError`."""
    try:
        tx.commit()
    except TypeDBDriverException as e:
        if has_code(e, ISOLATION_CONFLICT):
            raise ConcurrentWriteError("a concurrent transaction changed the same data; re-run the write") from e
        raise


def from_driver_value(value: Any) -> Any:
    """Driver values to plain Python. Datetimes become UTC ``datetime`` (nanoseconds are dropped)."""
    if hasattr(value, "datetime_without_nanos"):
        return value.datetime_without_nanos.astimezone(timezone.utc)
    return value
