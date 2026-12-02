"""Field declarations: the ``Key``/``Subject``/``Role`` markers, naming rules and annotation parsing."""

from __future__ import annotations

import inspect
import re
import types
import typing
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any, ClassVar

from .errors import ModelError

# Python type -> TypeQL value type. Order matters for isinstance checks: bool before int,
# datetime before date.
VALUE_TYPES: dict[type, str] = {
    str: "string",
    bool: "boolean",
    int: "integer",
    float: "double",
    Decimal: "decimal",
    datetime: "datetime-tz",
    date: "date",
}

# Names that would collide with keyword arguments of the public API, or with class attributes of records.
RESERVED_FIELD_NAMES = frozenset({
    "valid_from", "valid_to", "system_from", "system_to", "valid_at", "known_at", "on_gap",
    "typeql_label", "is_abstract",
})
TIMESTAMP_LABELS = ("valid-from", "valid-to", "system-from", "system-to")
BASE_FACT_LABEL = "bitemporal-fact"
SUBJECT_ROLE = "subject"



class FieldKind(Enum):
    KEY = "key"
    ATTRIBUTE = "attribute"
    SUBJECT = "subject"
    ROLE = "role"

    @property
    def is_role(self) -> bool:
        return self in (FieldKind.SUBJECT, FieldKind.ROLE)

    @property
    def marker_name(self) -> str:
        return self.value.title()


class Cardinality(Enum):
    ONE = "one"
    OPTIONAL = "optional"
    MANY = "many"

    @property
    def typeql_annotation(self) -> str:
        return _CARDINALITY_ANNOTATIONS[self]


_CARDINALITY_ANNOTATIONS = {
    Cardinality.ONE: "@card(1..1)",
    Cardinality.OPTIONAL: "@card(0..1)",
    Cardinality.MANY: "@card(0..)",
}


# --------------------------------------------------------------------------- markers

class Marker:
    """``Key[T]``, ``Subject[E]`` or ``Role[E]`` as written in a class annotation."""

    __slots__ = ("arg", "kind")

    def __init__(self, kind: FieldKind, arg: Any):
        self.kind = kind
        self.arg = arg

    def __repr__(self) -> str:
        return f"{self.kind.marker_name}[{self.arg!r}]"


class _MarkerType:
    def __init__(self, kind: FieldKind):
        self.kind = kind

    def __getitem__(self, arg: Any) -> Marker:
        return Marker(self.kind, arg)

    def __repr__(self) -> str:
        return self.kind.marker_name


Key = _MarkerType(FieldKind.KEY)
"""``Key[T]``: the entity's ``@key`` attribute. Entities only."""

Subject = _MarkerType(FieldKind.SUBJECT)
"""``Subject[E]``: a role that identifies the fact's timeline. Facts only."""

Role = _MarkerType(FieldKind.ROLE)
"""``Role[E]``, ``Role[E | None]``, ``Role[list[E]]``, ``Role[A | B]``: a versioned role. Facts only."""


class Field:
    """Per-field options, given as the field's default: ``daily_rate: float = Field(name="day-rate")``.

    ``name`` overrides the TypeQL label: the attribute type for an attribute, the role name for a role.
    """

    __slots__ = ("name",)

    def __init__(self, *, name: str):
        if not isinstance(name, str) or not _LABEL.fullmatch(name):
            raise ModelError(f"Field(name={name!r}): not a valid TypeQL label")
        self.name = name

    def __repr__(self) -> str:
        return f"Field(name={self.name!r})"


_LABEL = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")


@dataclass(frozen=True)
class FieldInfo:
    """A parsed field declaration."""

    python_name: str
    label: str
    kind: FieldKind
    cardinality: Cardinality
    declared_by: type
    value_type: type | None = None
    players: tuple[type, ...] = ()

    @property
    def is_role(self) -> bool:
        return self.kind.is_role


# --------------------------------------------------------------------------- naming

def class_label(name: str) -> str:
    """``CamelCase`` -> ``camel-case``."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "-", name).lower()


def field_label(name: str) -> str:
    """``snake_case`` -> ``snake-case``."""
    return name.replace("_", "-")


# --------------------------------------------------------------------------- annotation parsing

def _alternatives(annotation: Any) -> tuple[Any, ...]:
    if typing.get_origin(annotation) in (typing.Union, types.UnionType):
        return typing.get_args(annotation)
    return (annotation,)


def shape(annotation: Any, field_path: str) -> tuple[Cardinality, tuple[Any, ...]]:
    """Split an annotation into a cardinality and the alternatives it allows."""
    alternatives = list(_alternatives(annotation))
    optional = type(None) in alternatives
    alternatives = [alternative for alternative in alternatives if alternative is not type(None)]
    if any(typing.get_origin(alternative) is list for alternative in alternatives):
        if len(alternatives) != 1 or optional:
            raise ModelError(f"{field_path}: use list[T] on its own; an empty list already means none")
        inner = typing.get_args(alternatives[0])
        if len(inner) != 1:
            raise ModelError(f"{field_path}: list needs exactly one type argument")
        return Cardinality.MANY, _alternatives(inner[0])
    if not alternatives:
        raise ModelError(f"{field_path}: annotation allows only None")
    return (Cardinality.OPTIONAL if optional else Cardinality.ONE), tuple(alternatives)


def attribute_field(owner: type, name: str, annotation: Any, field_path: str,
                    kind: FieldKind = FieldKind.ATTRIBUTE) -> FieldInfo:
    cardinality, alternatives = shape(annotation, field_path)
    if len(alternatives) != 1 or alternatives[0] not in VALUE_TYPES:
        allowed = ", ".join(value_type.__name__ for value_type in VALUE_TYPES)
        raise ModelError(f"{field_path}: attribute type must be one of {allowed}, got {annotation!r}")
    if kind is FieldKind.KEY and cardinality is not Cardinality.ONE:
        raise ModelError(f"{field_path}: a Key can't be optional or a list")
    return FieldInfo(name, declared_label(owner, name), kind, cardinality, owner, value_type=alternatives[0])


def declared_label(owner: type, name: str) -> str:
    """The TypeQL label of field ``name``: its ``Field(name=...)`` override, or its kebab-cased name."""
    option = owner.__dict__.get(name)
    return option.name if isinstance(option, Field) else field_label(name)


def own_annotations(record_class: type) -> dict[str, Any]:
    """The field annotations a class declares itself, skipping private names and ``ClassVar``."""
    out = {}
    for name, annotation in inspect.get_annotations(record_class, eval_str=True).items():
        if name.startswith("_") or typing.get_origin(annotation) is ClassVar or annotation is ClassVar:
            continue
        out[name] = annotation
    for name, value in vars(record_class).items():
        if isinstance(value, Field) and name not in out:
            raise ModelError(f"{record_class.__name__}.{name}: {value!r} needs a type annotation")
    return out


def check_labels_unique(owner: type, fields: dict[str, FieldInfo]) -> None:
    """Two fields of one type can't map to the same TypeQL label."""
    seen: dict[str, str] = {}
    for field in fields.values():
        if field.label in seen:
            raise ModelError(f"{owner.__name__}: fields '{seen[field.label]}' and '{field.python_name}' both use the "
                             f"TypeQL label '{field.label}'")
        seen[field.label] = field.python_name


def check_name(owner: type, name: str) -> None:
    if name in RESERVED_FIELD_NAMES:
        raise ModelError(f"{owner.__name__}.{name}: '{name}' is reserved by the library")
