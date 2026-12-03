"""Checking a database's bitemporal invariants, for data that raw TypeQL writes may have broken (design §6).

The checks need no model: they run on every subtype of ``bitemporal-fact``.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from typedb.driver import Driver, Transaction, TransactionType

from . import _driver, _queries
from ._fields import BASE_FACT_LABEL, SYSTEM_FROM, SYSTEM_TO, VALID_FROM, VALID_TO
from ._schema import OVERLAP_FUNCTION
from ._schema.definitions import parse_schema


class Invariant(Enum):
    OVERLAP = "current versions of one timeline overlap in valid time"
    SYSTEM_INTERVAL = "system-to is not after system-from"
    VALID_INTERVAL = "valid-to is not after valid-from"


@dataclass(frozen=True)
class Violation:
    """An invariant that some versions break: their fact type's label, and their IIDs."""
    invariant: Invariant
    fact_label: str
    iids: tuple[str, ...]

    def __str__(self) -> str:
        return f"{self.fact_label} {', '.join(self.iids)}: {self.invariant.value}"


def check_database(driver: Driver, database: str) -> list[Violation]:
    """Every violation in ``database``, in one read transaction. A database with no fact types has nothing to
    check, and TypeDB rejects the checks' queries; nor does it have the overlap function (design §3)."""
    schema = parse_schema(_driver.schema(driver, database))
    if not any(("sub", BASE_FACT_LABEL) in definition.clauses for definition in schema.types.values()):
        return []
    with _driver.transaction(driver, database, TransactionType.READ) as tx:
        return [*(_overlaps(tx) if OVERLAP_FUNCTION in schema.functions else []),
                *_empty_intervals(tx, Invariant.SYSTEM_INTERVAL, SYSTEM_FROM, SYSTEM_TO),
                *_empty_intervals(tx, Invariant.VALID_INTERVAL, VALID_FROM, VALID_TO)]


def _overlaps(tx: Transaction) -> list[Violation]:
    pairs = {(row.get("type").get_label(), tuple(sorted((row.get(_queries.VERSION_NAME).get_iid(),
                                                         row.get("other").get_iid()))))
             for row in _driver.rows(tx, _queries.overlapping_current_versions_query())}
    return [Violation(Invariant.OVERLAP, fact_label, iids) for fact_label, iids in sorted(pairs)]


def _empty_intervals(tx: Transaction, invariant: Invariant, start_label: str, end_label: str) -> list[Violation]:
    found = {(row.get("type").get_label(), row.get(_queries.VERSION_NAME).get_iid())
             for row in _driver.rows(tx, _queries.empty_interval_query(start_label, end_label))}
    return [Violation(invariant, fact_label, (iid,)) for fact_label, iid in sorted(found)]
