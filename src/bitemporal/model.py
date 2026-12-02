"""The set of entity and fact types one fact base manages."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .errors import ModelError
from .fields import BASE_FACT_LABEL, SUBJECT_ROLE, TIMESTAMP_LABELS
from .records import Entity, Fact


class Model:
    """The set of entity and fact types a fact base manages.

    Players of fact roles and supertypes of entities are included automatically. Subtypes of an
    entity type must be listed (or referenced by a fact) to be part of the schema.
    """

    def __init__(self, types: Iterable[type]):
        self.entities: dict[str, type[Entity]] = {}
        self.facts: dict[str, type[Fact]] = {}
        pending = list(types)
        seen: set[type] = set()
        while pending:
            t = pending.pop()
            if t in seen:
                continue
            seen.add(t)
            if isinstance(t, type) and issubclass(t, Fact) and t is not Fact:
                self._register(t)
                pending.extend(p for f in t.fields().values() for p in f.players)
            elif isinstance(t, type) and issubclass(t, Entity) and t is not Entity:
                t.fields()
                self._register(t)
                supertype = t.supertype()
                if supertype is not None:
                    pending.append(supertype)
            else:
                raise ModelError(f"{t!r} is not an Entity or Fact subclass")
        self.attributes = self._collect_attributes()

    def _register(self, t: type[Entity] | type[Fact]) -> None:
        label = t.__label__
        other = self.entities.get(label) or self.facts.get(label)
        if other is not None and other is not t:
            raise ModelError(f"{t.__name__} and {other.__name__} both use the TypeQL label '{label}'")
        if label in TIMESTAMP_LABELS or label in (BASE_FACT_LABEL, SUBJECT_ROLE):
            raise ModelError(f"{t.__name__}: the label '{label}' is reserved")
        if issubclass(t, Fact):
            self.facts[label] = t
        else:
            self.entities[label] = t

    def _collect_attributes(self) -> dict[str, type]:
        attrs: dict[str, tuple[type, str]] = {}
        types: list[type[Entity] | type[Fact]] = [*self.entities.values(), *self.facts.values()]
        for t in types:
            for f in t.fields().values():
                if f.is_role:
                    continue
                assert f.value_type is not None
                if f.label in TIMESTAMP_LABELS:
                    raise ModelError(f"{t.__name__}.{f.python_name}: '{f.label}' is reserved")
                prev = attrs.get(f.label)
                if prev and prev[0] is not f.value_type:
                    raise ModelError(
                        f"attribute '{f.label}' is {prev[0].__name__} in {prev[1]} but "
                        f"{f.value_type.__name__} in {t.__name__}; TypeQL attribute types are global")
                attrs[f.label] = (f.value_type, t.__name__)
        return {label: vt for label, (vt, _) in attrs.items()}

    def fact_type(self, which: type[Fact] | str) -> type[Fact]:
        if isinstance(which, str):
            for t in self.facts.values():
                if which in (t.__label__, t.__name__):
                    return t
            raise ModelError(f"no fact type named '{which}' in this model")
        if self.facts.get(getattr(which, "__label__", "")) is not which:
            raise ModelError(f"{which!r} is not a fact type in this model")
        return which

    def entity_type(self, label: str) -> type[Entity]:
        try:
            return self.entities[label]
        except KeyError:
            raise ModelError(f"no entity type '{label}' in this model") from None

    def check_entity(self, t: type[Any]) -> None:
        if self.entities.get(getattr(t, "__label__", "")) is not t:
            raise ModelError(f"{t.__name__} is not an entity type in this model")

    def key_labels(self, fact_type: type[Fact]) -> list[str]:
        """The key attribute labels of every entity type in the model that can play one of the fact's
        roles (subtypes of a declared player included), sorted.

        TypeDB rejects a pattern that names an attribute type no candidate could own, so a query over
        a fact's players must list only these.
        """
        players = tuple(p for f in fact_type.fields().values() for p in f.players)
        return sorted({e.key_field().label for e in self.entities.values()
                       if not e.__abstract__ and issubclass(e, players)})
