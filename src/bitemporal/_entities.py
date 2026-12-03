"""Entities: inserting, updating and reading them. Entities aren't temporal, so an update overwrites their
attributes in place, and keeps no history."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from typing import Any

from typedb.driver import ConceptRow, Transaction, TransactionType

from . import _driver, _queries
from ._context import Context
from ._errors import EntityExistsError, EntityNotFoundError
from ._fields import FieldKind
from ._model import Model
from ._reading import stored_value
from ._records import Entity, Ref, to_ref


def insert_entity(tx: Transaction, entity: Entity) -> Ref[Any]:
    """Insert ``entity``. Raises :class:`EntityExistsError` if one with its key exists."""
    ref = to_ref(entity)
    if _exists(tx, ref):
        raise EntityExistsError(f"{ref!r} already exists; update it instead")
    tx.query(_queries.insert_entity_query(entity)).resolve()
    return ref


def update_entity(tx: Transaction, entity: Entity) -> Ref[Any]:
    """Overwrite the stored entity with ``entity``'s key with ``entity``'s values. Only the attributes its type
    declares change. Raises :class:`EntityNotFoundError` if there is no such entity."""
    ref = to_ref(entity)
    if not _exists(tx, ref):
        raise EntityNotFoundError(f"{ref!r} does not exist; insert it instead")
    fields = [field for field in type(entity).fields().values() if field.kind is not FieldKind.KEY]
    if fields:
        tx.query(_queries.delete_entity_attributes_query(ref, [field.label for field in fields])).resolve()
    insert = _queries.insert_entity_attributes_query(ref, entity, fields)
    if insert is not None:
        tx.query(insert).resolve()
    return ref


def _exists(tx: Transaction, ref: Ref[Any]) -> bool:
    return bool(_driver.rows(tx, _queries.entity_exists_query(ref)))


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
