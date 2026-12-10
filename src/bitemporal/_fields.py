"""Field declarations: field kinds and cardinalities, ``Field`` options, naming rules and annotation parsing."""

from __future__ import annotations

import collections.abc
import inspect
import re
import types
import typing
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Annotated, Any, ClassVar

from ._errors import ModelError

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

KEYWORD_ARGUMENT_NAMES = frozenset({
    "valid_from", "valid_to", "system_from", "system_to", "valid_at", "known_at", "on_gap",
})
"""Keyword arguments of the public API that sit beside field names, so no field can use them."""
VALID_FROM, VALID_TO, SYSTEM_FROM, SYSTEM_TO = "valid-from", "valid-to", "system-from", "system-to"
TIMESTAMP_LABELS = (VALID_FROM, VALID_TO, SYSTEM_FROM, SYSTEM_TO)
BASE_FACT_LABEL = "bitemporal-fact"
FACT_ID_LABEL = "fact-id"
SUBJECT_ROLE = "subject"
TIMELINE_LOCK_LABEL, TIMELINE_KEY_LABEL, LAST_WRITE_LABEL = "timeline-lock", "timeline-key", "last-write"
RESERVED_LABELS = frozenset({*TIMESTAMP_LABELS, BASE_FACT_LABEL, FACT_ID_LABEL,
                             TIMELINE_LOCK_LABEL, TIMELINE_KEY_LABEL, LAST_WRITE_LABEL})
"""The types the base schema defines. Type labels are global in TypeQL, so no model type can use them."""


class FieldKind(Enum):
    KEY = "Key"
    ATTRIBUTE = "attribute"
    SUBJECT = "Subject"
    ROLE = "Role"
    FACT_ID = "FactId"

    @property
    def is_role(self) -> bool:
        return self in (FieldKind.SUBJECT, FieldKind.ROLE)

    @property
    def is_identity(self) -> bool:
        """Whether the field identifies a fact's timeline."""
        return self in (FieldKind.SUBJECT, FieldKind.FACT_ID)

    @property
    def marker_name(self) -> str:
        """The marker that declares a field of this kind: ``Key``, ``Subject``, ``Role`` or ``FactId``."""
        return self.value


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


# --------------------------------------------------------------------------- per-field options

_LABEL = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")


class FieldOptions:
    """What ``Field(...)`` returns: per-field options, read when the class's fields are parsed."""

    __slots__ = ("name",)

    def __init__(self, *, name: str):
        if not isinstance(name, str) or not _LABEL.fullmatch(name):
            raise ModelError(f"Field(name={name!r}): not a valid TypeQL label")
        self.name = name

    def __repr__(self) -> str:
        return f"Field(name={self.name!r})"


def Field(*, name: str) -> Any:
    """Per-field options, given as the field's default: ``daily_rate: float = Field(name="day-rate")``.

    ``name`` overrides the TypeQL label: the attribute type for an attribute, the role name for a role.
    Typed as ``Any`` so that the default type-checks against any field annotation.
    """
    return FieldOptions(name=name)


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

def union_members(annotation: Any) -> tuple[Any, ...]:
    """``A | B`` -> ``(A, B)``; anything else -> ``(annotation,)``."""
    if typing.get_origin(annotation) in (typing.Union, types.UnionType):
        return typing.get_args(annotation)
    return (annotation,)


@dataclass(frozen=True)
class ParsedAnnotation:
    """A field annotation taken apart: ``Sequence[Role[A | B]]`` is (ROLE, MANY, ``Ref[A | B]``)."""
    kind: FieldKind
    cardinality: Cardinality
    element_type: Any


def parse_annotation(annotation: Any, field_path: str) -> ParsedAnnotation:
    members = union_members(annotation)
    present = [member for member in members if member is not type(None)]
    optional = len(present) < len(members)
    if not present:
        raise ModelError(f"{field_path}: annotation allows only None")
    if len(present) > 1:
        if any(_marker_kind(member) is not None for member in present):
            raise ModelError(f"{field_path}: put alternative players inside one marker, e.g. Role[A | B]")
        return ParsedAnnotation(FieldKind.ATTRIBUTE, Cardinality.ONE, annotation)
    element = present[0]
    origin = typing.get_origin(element)
    if origin is list:
        raise ModelError(f"{field_path}: use Sequence[T] rather than list[T]; a fact's values are read-only")
    if origin is collections.abc.Sequence:
        if optional:
            raise ModelError(f"{field_path}: use Sequence[T] on its own; an empty sequence already means none")
        (element,) = typing.get_args(element)
        cardinality = Cardinality.MANY
    else:
        cardinality = Cardinality.OPTIONAL if optional else Cardinality.ONE
    kind = _marker_kind(element) or FieldKind.ATTRIBUTE
    if kind is not FieldKind.ATTRIBUTE:
        element = typing.get_args(element)[0]
    return ParsedAnnotation(kind, cardinality, element)


def _marker_kind(annotation: Any) -> FieldKind | None:
    """The kind a ``Key``, ``Subject`` or ``Role`` marker gives, or None for an unmarked annotation."""
    if typing.get_origin(annotation) is not Annotated:
        return None
    return next((item for item in annotation.__metadata__ if isinstance(item, FieldKind)), None)


def attribute_field(owner: type, name: str, parsed: ParsedAnnotation, field_path: str) -> FieldInfo:
    if parsed.element_type not in VALUE_TYPES:
        allowed = ", ".join(value_type.__name__ for value_type in VALUE_TYPES)
        raise ModelError(f"{field_path}: attribute type must be one of {allowed}, got {parsed.element_type!r}")
    if parsed.kind in (FieldKind.KEY, FieldKind.FACT_ID) and parsed.cardinality is not Cardinality.ONE:
        raise ModelError(f"{field_path}: a {parsed.kind.marker_name} can't be optional or a sequence")
    return FieldInfo(name, declared_label(owner, name), parsed.kind, parsed.cardinality, owner,
                     value_type=parsed.element_type)


def declared_label(owner: type, name: str) -> str:
    """The TypeQL label of field ``name``: its ``Field(name=...)`` override, or its kebab-cased name."""
    option = owner.__dict__.get(name)
    return option.name if isinstance(option, FieldOptions) else field_label(name)


def own_annotations(record_class: type) -> dict[str, Any]:
    """The field annotations a class declares itself, skipping private names and ``ClassVar``."""
    out = {}
    for name, annotation in inspect.get_annotations(record_class, eval_str=True).items():
        if name.startswith("_") or typing.get_origin(annotation) is ClassVar or annotation is ClassVar:
            continue
        out[name] = annotation
    for name, value in vars(record_class).items():
        if isinstance(value, FieldOptions) and name not in out:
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

