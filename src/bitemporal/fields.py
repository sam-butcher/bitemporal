"""Field declarations: the ``Key``/``Subject``/``Role`` markers, naming rules and annotation parsing."""

from __future__ import annotations

import inspect
import re
import types
import typing
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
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

# Names that would collide with keyword arguments of the public API.
RESERVED_FIELD_NAMES = frozenset(
    {"valid_from", "valid_to", "system_from", "system_to", "valid_at", "known_at", "on_gap"}
)
TIMESTAMP_LABELS = ("valid-from", "valid-to", "system-from", "system-to")
BASE_FACT_LABEL = "bitemporal-fact"
SUBJECT_ROLE = "subject"

_CARD_ANNOTATIONS = {"one": "@card(1..1)", "optional": "@card(0..1)", "many": "@card(0..)"}


# --------------------------------------------------------------------------- markers

class Marker:
    """``Key[T]``, ``Subject[E]`` or ``Role[E]`` as written in a class annotation."""

    __slots__ = ("arg", "kind")

    def __init__(self, kind: str, arg: Any):
        self.kind = kind
        self.arg = arg

    def __repr__(self) -> str:
        return f"{self.kind.title()}[{self.arg!r}]"


class _MarkerType:
    def __init__(self, kind: str):
        self.kind = kind

    def __getitem__(self, arg: Any) -> Marker:
        return Marker(self.kind, arg)

    def __repr__(self) -> str:
        return self.kind.title()


Key = _MarkerType("key")
"""``Key[T]``: the entity's ``@key`` attribute. Entities only."""

Subject = _MarkerType("subject")
"""``Subject[E]``: a role that identifies the fact's timeline. Facts only."""

Role = _MarkerType("role")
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

    name: str  # Python attribute name
    label: str  # TypeQL attribute-type label, or role name
    kind: str  # "key" | "attribute" | "subject" | "role"
    card: str  # "one" | "optional" | "many"
    declared_by: type
    value_type: type | None = None  # attributes
    players: tuple[type, ...] = ()  # roles

    @property
    def is_role(self) -> bool:
        return self.kind in ("subject", "role")

    @property
    def typeql_card(self) -> str:
        return _CARD_ANNOTATIONS[self.card]


# --------------------------------------------------------------------------- naming

def class_label(name: str) -> str:
    """``CamelCase`` -> ``camel-case``."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "-", name).lower()


def field_label(name: str) -> str:
    """``snake_case`` -> ``snake-case``."""
    return name.replace("_", "-")


# --------------------------------------------------------------------------- annotation parsing

def _alternatives(tp: Any) -> tuple[Any, ...]:
    if typing.get_origin(tp) in (typing.Union, types.UnionType):
        return typing.get_args(tp)
    return (tp,)


def shape(tp: Any, where: str) -> tuple[str, tuple[Any, ...]]:
    """Split an annotation into a cardinality and the alternatives it allows."""
    alts = list(_alternatives(tp))
    optional = type(None) in alts
    alts = [a for a in alts if a is not type(None)]
    if any(typing.get_origin(a) is list for a in alts):
        if len(alts) != 1 or optional:
            raise ModelError(f"{where}: use list[T] on its own; an empty list already means none")
        inner = typing.get_args(alts[0])
        if len(inner) != 1:
            raise ModelError(f"{where}: list needs exactly one type argument")
        return "many", _alternatives(inner[0])
    if not alts:
        raise ModelError(f"{where}: annotation allows only None")
    return ("optional" if optional else "one"), tuple(alts)


def attribute_field(owner: type, name: str, tp: Any, where: str, kind: str = "attribute") -> FieldInfo:
    card, alts = shape(tp, where)
    if len(alts) != 1 or alts[0] not in VALUE_TYPES:
        allowed = ", ".join(t.__name__ for t in VALUE_TYPES)
        raise ModelError(f"{where}: attribute type must be one of {allowed}, got {tp!r}")
    if kind == "key" and card != "one":
        raise ModelError(f"{where}: a Key can't be optional or a list")
    return FieldInfo(name, declared_label(owner, name), kind, card, owner, value_type=alts[0])


def declared_label(owner: type, name: str) -> str:
    """The TypeQL label of field ``name``: its ``Field(name=...)`` override, or its kebab-cased name."""
    option = owner.__dict__.get(name)
    return option.name if isinstance(option, Field) else field_label(name)


def own_annotations(klass: type) -> dict[str, Any]:
    """The field annotations a class declares itself, skipping private names and ``ClassVar``."""
    out = {}
    for name, tp in inspect.get_annotations(klass, eval_str=True).items():
        if name.startswith("_") or typing.get_origin(tp) is ClassVar or tp is ClassVar:
            continue
        out[name] = tp
    for name, value in vars(klass).items():
        if isinstance(value, Field) and name not in out:
            raise ModelError(f"{klass.__name__}.{name}: {value!r} needs a type annotation")
    return out


def check_labels_unique(owner: type, fields: dict[str, FieldInfo]) -> None:
    """Two fields of one type can't map to the same TypeQL label."""
    seen: dict[str, str] = {}
    for f in fields.values():
        if f.label in seen:
            raise ModelError(f"{owner.__name__}: fields '{seen[f.label]}' and '{f.name}' both use the "
                             f"TypeQL label '{f.label}'")
        seen[f.label] = f.name


def check_name(owner: type, name: str) -> None:
    if name in RESERVED_FIELD_NAMES:
        raise ModelError(f"{owner.__name__}.{name}: '{name}' is reserved by the library")
