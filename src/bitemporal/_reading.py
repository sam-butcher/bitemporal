"""Reading from the database: running read queries and decoding their rows into entities and
:class:`Version`s."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from typedb.driver import ConceptRow, Transaction, TransactionType

from . import _driver, _queries
from ._context import Context
from ._errors import EntityNotFoundError
from ._fields import SYSTEM_FROM, SYSTEM_TO, VALID_FROM, VALID_TO, Cardinality, FieldInfo
from ._interval import Interval
from ._model import Model
from ._records import Entity, Fact, FactT, Ref
from ._results import Version


def read_entity(context: Context, ref: Ref[Any]) -> Entity:
    """The entity ``ref`` refers to, with the attributes its type declares."""
    with context.transaction(TransactionType.READ) as tx:
        rows = _driver.rows(tx, _queries.load_entity_query(ref))
    if not rows:
        raise EntityNotFoundError(f"{ref!r} does not exist")
    return _build_entity(context.model, rows)


def _build_entity(model: Model, rows: Sequence[ConceptRow]) -> Entity:
    """An entity from the rows of :func:`~.queries.load_entity_query`: its concrete type, and each attribute."""
    entity_type = model.entity_type(rows[0].get("t").get_label())
    fields_by_label = {field.label: field for field in entity_type.fields().values()}
    values: defaultdict[str, list[Any]] = defaultdict(list)
    for row in rows:
        attribute = row.get("a")
        field = fields_by_label.get(attribute.get_type().get_label())
        if field is not None:
            values[field.python_name].append(_driver.from_driver_value(attribute.get_value()))
    fields = entity_type.fields()
    return entity_type(**{name: stored_value(fields[name], found) for name, found in values.items()})


def stored_value(field: FieldInfo, values: Sequence[Any]) -> Any:
    """A field's value from the values stored for it: the list itself, its one value, or None."""
    if field.cardinality is Cardinality.MANY:
        return values
    return values[0] if values else None


@contextmanager
def open_reader(context: Context) -> Iterator[VersionReader]:
    """A reader over one read transaction, for reads that must see the same data."""
    with context.transaction(TransactionType.READ) as tx:
        yield VersionReader(tx, context.model)


def read_versions(context: Context, fact_types: Iterable[type[FactT]],
                  filter_patterns: Sequence[str]) -> list[Version[FactT]]:
    """The versions of each fact type that pass every filter, read in one transaction."""
    with open_reader(context) as reader:
        return [version for fact_type in fact_types for version in reader.read(fact_type, filter_patterns)]


class VersionReader:
    """Reads the versions of the model's fact types, inside a transaction that the caller owns."""

    def __init__(self, tx: Transaction, model: Model):
        self._tx = tx
        self._model = model

    def read(self, fact_type: type[FactT], filter_patterns: Sequence[str] = ()) -> list[Version[FactT]]:
        """The versions of ``fact_type`` that pass every filter (TypeQL patterns on ``$f``), in no
        particular order."""
        query = _queries.read_versions_query(fact_type, filter_patterns, self._model.key_labels(fact_type))
        roles_by_label = _roles_by_label(fact_type)
        values_by_iid: defaultdict[str, _VersionValues] = defaultdict(_VersionValues)
        for row in _driver.rows(self._tx, query):
            values = values_by_iid[row.get(_queries.VERSION_NAME).get_iid()]
            self._collect_attribute(row, values)
            self._collect_player(row, values, roles_by_label)
        return [_build_version(fact_type, iid, values) for iid, values in values_by_iid.items()]

    @staticmethod
    def _collect_attribute(row: ConceptRow, values: _VersionValues) -> None:
        attribute = row.get("attribute")
        if attribute is not None:
            label = attribute.get_type().get_label()
            values.attributes_by_label[label].add(_driver.from_driver_value(attribute.get_value()))

    def _collect_player(self, row: ConceptRow, values: _VersionValues,
                        roles_by_label: dict[str, FieldInfo]) -> None:
        """Record the row's role player, if it plays one of the fact's declared roles."""
        role = row.get("role")
        fact_field = None if role is None else roles_by_label.get(role.get_label())
        if fact_field is None:
            return
        player_type = self._model.entity_type(row.get("player-type").get_label())
        key = row.get("player-key")
        if key.get_type().get_label() != player_type.key_field().label:
            return  # another entity type's key attribute, owned by this player as a plain attribute
        values.players_by_field[fact_field.python_name].add(
            Ref(player_type, _driver.from_driver_value(key.get_value())))


@dataclass
class _VersionValues:
    """Everything read about one version, gathered from the rows it came back in."""
    attributes_by_label: defaultdict[str, set[Any]] = field(default_factory=lambda: defaultdict(set))
    players_by_field: defaultdict[str, set[Ref[Any]]] = field(default_factory=lambda: defaultdict(set))

    def field_value(self, fact_field: FieldInfo) -> Any:
        if fact_field.is_role:
            return stored_value(fact_field, sorted(self.players_by_field[fact_field.python_name]))
        return stored_value(fact_field, sorted(self.attributes_by_label[fact_field.label]))

    def start(self, label: str) -> datetime:
        return next(iter(self.attributes_by_label[label]))

    def end(self, label: str) -> datetime | None:
        return next(iter(self.attributes_by_label[label]), None)


def _roles_by_label(fact_type: type[Fact]) -> dict[str, FieldInfo]:
    """The fact's role fields, keyed by scoped role label (``employment:employer``)."""
    return {f"{fact_type.typeql_label}:{fact_field.label}": fact_field
            for fact_field in fact_type.fields().values() if fact_field.is_role}


def _build_version(fact_type: type[FactT], iid: str, values: _VersionValues) -> Version[FactT]:
    content = {name: values.field_value(fact_field) for name, fact_field in fact_type.fields().items()}
    return Version(fact_type(**content),
                   Interval(values.start(VALID_FROM), values.end(VALID_TO)),
                   Interval(values.start(SYSTEM_FROM), values.end(SYSTEM_TO)), iid)
