"""Building fact and entity classes from a database's schema, for the string API (design §3, §5.4).

TypeDB can't query annotations such as ``@card`` and ``@key``, so the classes are built from the
canonical ``define`` text that ``type_schema()`` exports. Only the shapes this library's own schema
generation produces are accepted; anything else raises :class:`SchemaMismatchError`.
"""

from __future__ import annotations

import keyword
import operator
import re
import types
from collections.abc import Sequence
from dataclasses import dataclass
from functools import reduce
from typing import Any

from .errors import ModelError, SchemaMismatchError
from .fields import BASE_FACT_LABEL, FACT_ID_LABEL, RESERVED_FIELD_NAMES, VALUE_TYPES, Cardinality, Field, field_label
from .model import Model
from .records import Entity, Fact, FactId, Key, Role, Subject

_VALUE_TYPES_BY_NAME = {name: value_type for value_type, name in VALUE_TYPES.items()}
_CARDINALITIES_BY_ANNOTATION = {cardinality.typeql_annotation: cardinality for cardinality in Cardinality}
_KEY_ANNOTATION = "@key"
_ABSTRACT_ANNOTATION = "@abstract"


@dataclass(frozen=True)
class Definition:
    """One type's definition: ``entity person, owns person-id @key, plays employment:employee;`` is
    kind ``entity``, label ``person``, and two clauses, each split into words."""
    kind: str
    label: str
    annotations: tuple[str, ...]
    clauses: tuple[tuple[str, ...], ...]


def parse_definitions(schema: str) -> dict[str, Definition]:
    """The entity, relation and attribute definitions in canonical ``define`` text, by label."""
    definitions = {}
    for statement in _statements(schema):
        kind, _, body = statement.partition(" ")
        if kind not in ("entity", "relation", "attribute"):
            continue
        header, *clauses = re.split(r",\s+", body.strip().removesuffix(";"))
        label, *annotations = header.split()
        definitions[label] = Definition(kind, label, tuple(annotations), tuple(tuple(c.split()) for c in clauses))
    return definitions


def _statements(schema: str) -> list[str]:
    """The top-level statements after ``define``; each starts on an unindented line."""
    statements: list[list[str]] = []
    for line in schema.splitlines():
        if not line.strip() or line.strip() == "define":
            continue
        if not line[0].isspace() or not statements:
            statements.append([])
        statements[-1].append(line)
    return ["\n".join(lines) for lines in statements]


def types_from_schema(schema: str, fact_label: str, model: Model) -> list[type[Entity] | type[Fact]]:
    """A class for the fact type ``fact_label``, plus one for each entity type its roles need that
    ``model`` lacks: the players, their supertypes and their subtypes."""
    builder = _ClassBuilder(parse_definitions(schema), model)
    builder.fact(fact_label)
    return list(builder.built.values())


class _ClassBuilder:
    def __init__(self, definitions: dict[str, Definition], model: Model):
        self._definitions = definitions
        self._model = model
        self.built: dict[str, type[Entity] | type[Fact]] = {}

    def fact(self, label: str) -> type[Fact]:
        definition = self._definition(label, "relation")
        if ("sub", BASE_FACT_LABEL) not in definition.clauses:
            raise SchemaMismatchError(f"'{label}' is not a bitemporal fact type: it doesn't subtype {BASE_FACT_LABEL}")
        if definition.annotations:
            raise SchemaMismatchError(f"'{label}': unexpected {' '.join(definition.annotations)}")
        fields = _Fields(label)
        for clause in definition.clauses:
            if clause[0] == "relates":
                fields.add(*self._role_field(label, clause))
            elif clause[0] == "owns":
                fields.add(clause[1], self._fact_attribute_annotation(label, clause))
            elif clause != ("sub", BASE_FACT_LABEL):
                raise SchemaMismatchError(f"'{label}': unexpected '{' '.join(clause)}'")
        fact_type = _create_class(Fact, label, fields, {})
        self.built[label] = fact_type
        return fact_type

    def entity(self, label: str) -> type[Entity]:
        known = self._model.entities.get(label) or self.built.get(label)
        if known is not None:
            assert issubclass(known, Entity)
            return known
        definition = self._definition(label, "entity")
        if set(definition.annotations) - {_ABSTRACT_ANNOTATION}:
            raise SchemaMismatchError(f"'{label}': unexpected {' '.join(definition.annotations)}")
        supertype: type[Entity] = Entity
        fields = _Fields(label)
        for clause in definition.clauses:
            if clause[0] == "sub" and len(clause) == 2:
                supertype = self.entity(clause[1])
            elif clause[0] == "owns":
                fields.add(clause[1], self._entity_attribute_annotation(label, clause))
            elif clause[0] != "plays":
                raise SchemaMismatchError(f"'{label}': unexpected '{' '.join(clause)}'")
        is_abstract = _ABSTRACT_ANNOTATION in definition.annotations
        entity_type = _create_class(supertype, label, fields, {"abstract": is_abstract})
        self.built[label] = entity_type
        for subtype in self._subtypes(label):
            self.entity(subtype)
        return entity_type

    def _role_field(self, fact_label: str, clause: tuple[str, ...]) -> tuple[str, Any]:
        """The role's name and annotation, from ``relates <role> [as subject] @card(...)``."""
        match clause:
            case ("relates", role, "as", "subject", "@card(1..1)"):
                return role, Subject[self._players(fact_label, role)]  # type: ignore[misc]
            case ("relates", role, annotation) if annotation in _CARDINALITIES_BY_ANNOTATION:
                return role, _with_cardinality(Role[self._players(fact_label, role)],  # type: ignore[misc]
                                               _CARDINALITIES_BY_ANNOTATION[annotation])
        raise SchemaMismatchError(f"'{fact_label}': unexpected '{' '.join(clause)}'")

    def _players(self, fact_label: str, role: str) -> Any:
        """The union of the entity types that declare ``plays <fact>:<role>``."""
        role_type = f"{fact_label}:{role}"
        players = [self.entity(definition.label) for definition in self._definitions.values()
                   if definition.kind == "entity" and ("plays", role_type) in definition.clauses]
        if not players:
            raise SchemaMismatchError(f"'{fact_label}': no entity type plays {role_type}")
        return reduce(operator.or_, players)

    def _fact_attribute_annotation(self, owner: str, clause: tuple[str, ...]) -> Any:
        """The annotation for ``owns <id> @card(1..1)``, where the attribute subtypes ``fact-id``, or else
        for ``owns <attribute> @card(...)``."""
        if not self._is_fact_id(clause[1]):
            return self._attribute_annotation(owner, clause)
        if clause[2:] != (Cardinality.ONE.typeql_annotation,):
            raise SchemaMismatchError(f"'{owner}': unexpected '{' '.join(clause)}'")
        return FactId[self._value_type(owner, clause[1])]  # type: ignore[misc]

    def _attribute_annotation(self, owner: str, clause: tuple[str, ...]) -> Any:
        """The annotation for ``owns <attribute> @card(...)``."""
        if self._is_fact_id(clause[1]):
            raise SchemaMismatchError(f"'{owner}' owns '{clause[1]}', a {FACT_ID_LABEL}, as an ordinary attribute")
        match clause:
            case ("owns", attribute, annotation) if annotation in _CARDINALITIES_BY_ANNOTATION:
                return _with_cardinality(self._value_type(owner, attribute), _CARDINALITIES_BY_ANNOTATION[annotation])
        raise SchemaMismatchError(f"'{owner}': unexpected '{' '.join(clause)}'")

    def _entity_attribute_annotation(self, owner: str, clause: tuple[str, ...]) -> Any:
        """The annotation for ``owns <attribute> @key`` or ``owns <attribute> @card(...)``."""
        if clause[2:] == (_KEY_ANNOTATION,):
            return Key[self._value_type(owner, clause[1])]  # type: ignore[misc]
        return self._attribute_annotation(owner, clause)

    def _is_fact_id(self, attribute: str) -> bool:
        return ("sub", FACT_ID_LABEL) in self._definition(attribute, "attribute").clauses

    def _value_type(self, owner: str, attribute: str) -> type:
        """The value type of a plain attribute: one whose only clauses are its value type, and
        ``sub fact-id`` for an id."""
        definition = self._definition(attribute, "attribute")
        value_clauses = [clause for clause in definition.clauses if clause != ("sub", FACT_ID_LABEL)]
        match definition.annotations, value_clauses:
            case (), [("value", name)] if name in _VALUE_TYPES_BY_NAME:
                return _VALUE_TYPES_BY_NAME[name]
        raise SchemaMismatchError(f"'{owner}' owns '{attribute}', which isn't a plain attribute of a supported "
                                  f"value type: {', '.join(VALUE_TYPES.values())}")

    def _subtypes(self, label: str) -> list[str]:
        return [definition.label for definition in self._definitions.values()
                if definition.kind == "entity" and ("sub", label) in definition.clauses]

    def _definition(self, label: str, kind: str) -> Definition:
        definition = self._definitions.get(label)
        if definition is None:
            raise ModelError(f"no {kind} type '{label}' in the database schema")
        if definition.kind != kind:
            raise SchemaMismatchError(f"'{label}' is {definition.kind} type, not {kind} type")
        return definition


class _Fields:
    """The annotations and ``Field`` options of a class being built, by Python name."""

    def __init__(self, owner: str):
        self._owner = owner
        self.annotations: dict[str, Any] = {}
        self.options: dict[str, Any] = {}

    def add(self, label: str, annotation: Any) -> None:
        name = label.replace("-", "_")
        if not name.isidentifier() or keyword.iskeyword(name) or name.startswith("_") or name in RESERVED_FIELD_NAMES:
            raise SchemaMismatchError(f"'{self._owner}': '{label}' can't be the name of a Python field")
        if name in self.annotations:
            raise SchemaMismatchError(f"'{self._owner}': two fields would both be named '{name}' in Python")
        self.annotations[name] = annotation
        if field_label(name) != label:
            self.options[name] = Field(name=label)


def _with_cardinality(annotation: Any, cardinality: Cardinality) -> Any:
    if cardinality is Cardinality.OPTIONAL:
        return annotation | None
    if cardinality is Cardinality.MANY:
        return Sequence[annotation]
    return annotation


def _create_class(base: type, label: str, fields: _Fields, keywords: dict[str, Any]) -> Any:
    """The record class for ``label``, named in CamelCase, as if declared in Python."""
    name = "".join(part[:1].upper() + part[1:] for part in re.split(r"[-_]", label))
    namespace = {"__annotations__": fields.annotations, "__module__": __name__, **fields.options}
    try:
        return types.new_class(name, (base,), {"label": label, **keywords}, lambda ns: ns.update(namespace))
    except ModelError as error:
        if isinstance(error, SchemaMismatchError):
            raise
        raise SchemaMismatchError(f"'{label}': {error}") from error

