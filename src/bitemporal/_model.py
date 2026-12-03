"""The set of entity and fact types one fact base manages."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from ._errors import ModelError
from ._fields import RESERVED_LABELS, FieldKind
from ._records import Entity, Fact


@dataclass(frozen=True)
class AttributeType:
    """What the model needs of one attribute label: its value type, and whether it's a FactId, which
    subtypes ``fact-id``."""
    value_type: type
    is_fact_id: bool

    def __str__(self) -> str:
        name = self.value_type.__name__
        return f"FactId[{name}]" if self.is_fact_id else name


class Model:
    """The set of entity and fact types a fact base manages.

    Players of fact roles and supertypes of entities are included automatically. Subtypes of an
    entity type must be listed (or referenced by a fact) to be part of the schema.
    """

    def __init__(self, types: Iterable[type]):
        self.entities: dict[str, type[Entity]] = {}
        self.facts: dict[str, type[Fact]] = {}
        for record_type in _with_related_types(types):
            self._register(record_type)
        self.attributes = self._attribute_types()

    def _register(self, record_type: type[Entity] | type[Fact]) -> None:
        label = record_type.typeql_label
        other = self.entities.get(label) or self.facts.get(label)
        if other is not None and other is not record_type:
            raise ModelError(f"{record_type.__name__} and {other.__name__} both use the TypeQL label '{label}'")
        if label in RESERVED_LABELS:
            raise ModelError(f"{record_type.__name__}: the label '{label}' is reserved")
        if issubclass(record_type, Fact):
            self.facts[label] = record_type
        else:
            self.entities[label] = record_type

    def _attribute_types(self) -> dict[str, AttributeType]:
        """Each attribute label's type, checked to be the same everywhere the label is used: TypeQL attribute
        types are global. A FactId's label can't also be an ordinary attribute, as the overlap check finds a
        timeline's versions by any attribute that subtypes ``fact-id``."""
        found: dict[str, tuple[AttributeType, str]] = {}
        record_types: list[type[Entity] | type[Fact]] = [*self.entities.values(), *self.facts.values()]
        for record_type in record_types:
            for field in record_type.fields().values():
                if field.is_role:
                    continue
                where = f"{record_type.__name__}.{field.python_name}"
                if field.label in RESERVED_LABELS:
                    raise ModelError(f"{where}: '{field.label}' is reserved")
                assert field.value_type is not None
                attribute = AttributeType(field.value_type, field.kind is FieldKind.FACT_ID)
                known, first_use = found.setdefault(field.label, (attribute, where))
                if known != attribute:
                    raise ModelError(f"attribute '{field.label}' is {known} in {first_use} but {attribute} in "
                                     f"{where}; TypeQL attribute types are global")
        return {label: attribute for label, (attribute, _) in found.items()}

    def with_types(self, types: Iterable[type]) -> Model:
        """This model with more types in it."""
        return Model([*self.entities.values(), *self.facts.values(), *types])

    def fact_type(self, which: type[Fact] | str) -> type[Fact]:
        """The model's fact type: the class itself, or the one with TypeQL label ``which``."""
        if isinstance(which, str):
            try:
                return self.facts[which]
            except KeyError:
                raise ModelError(f"no fact type '{which}' in this model") from None
        if self.facts.get(getattr(which, "typeql_label", "")) is not which:
            raise ModelError(f"{which!r} is not a fact type in this model")
        return which

    def entity_type(self, label: str) -> type[Entity]:
        try:
            return self.entities[label]
        except KeyError:
            raise ModelError(f"no entity type '{label}' in this model") from None

    def check_entity(self, entity_type: type[Any]) -> None:
        if self.entities.get(getattr(entity_type, "typeql_label", "")) is not entity_type:
            raise ModelError(f"{entity_type.__name__} is not an entity type in this model")

    def key_labels(self, fact_type: type[Fact]) -> list[str]:
        """The key attribute labels of every entity type in the model that can play one of the fact's
        roles (subtypes of a declared player included), sorted.

        TypeDB rejects a pattern that names an attribute type no candidate could own, so a query over
        a fact's players must list only these.
        """
        players = tuple(player for field in fact_type.fields().values() for player in field.players)
        return sorted({entity.key_field().label for entity in self.entities.values()
                       if not entity.is_abstract and issubclass(entity, players)})


def _with_related_types(types: Iterable[type]) -> list[type[Entity] | type[Fact]]:
    """The given types, plus every role player of a listed fact and every supertype of a listed entity."""
    found: list[type[Entity] | type[Fact]] = []
    pending = list(types)
    while pending:
        record_type = pending.pop()
        if record_type in found:
            continue
        if isinstance(record_type, type) and issubclass(record_type, Fact) and record_type is not Fact:
            pending += [player for field in record_type.fields().values() for player in field.players]
        elif isinstance(record_type, type) and issubclass(record_type, Entity) and record_type is not Entity:
            supertype = record_type.supertype()
            if supertype is not None:
                pending.append(supertype)
        else:
            raise ModelError(f"{record_type!r} is not an Entity or Fact subclass")
        found.append(record_type)
    return found
