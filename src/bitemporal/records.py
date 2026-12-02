"""Declaring entities and bitemporal facts as Python classes.

    class Person(Entity):
        person_id: Key[str]
        full_name: str

    class Employment(Fact):
        employee: Subject[Person]                  # identifies the timeline
        employer: Role[Company | Charity]          # versioned content
        daily_rate: float                          # versioned content

Instances are immutable: a fact's content changes by writing a new version, and an entity's by
inserting it again.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar, Generic, TypeVar

from .errors import InvalidFactError, ModelError
from .fields import (
    BASE_FACT_LABEL,
    SUBJECT_ROLE,
    Cardinality,
    FieldInfo,
    FieldKind,
    Marker,
    attribute_field,
    check_labels_unique,
    check_name,
    class_label,
    declared_label,
    own_annotations,
    shape,
)
from .values import coerce_value

# --------------------------------------------------------------------------- references

E = TypeVar("E", bound="Entity")


@dataclass(frozen=True)
class Ref(Generic[E]):
    """A reference to an entity by its concrete type and key value."""
    type: type[E]
    key: Any

    def __repr__(self) -> str:
        return f"{self.type.__name__}.ref({self.key!r})"


def to_ref(value: Any) -> Ref[Any]:
    if isinstance(value, Ref):
        return value
    if isinstance(value, Entity):
        return Ref(type(value), getattr(value, type(value).key_field().python_name))
    raise TypeError(f"expected an entity or a Ref, got {value!r}")


# --------------------------------------------------------------------------- field values

_MISSING: Any = object()


def _role_field(owner: type, name: str, marker: Marker, where: str) -> FieldInfo:
    cardinality, alts = shape(marker.arg, where)
    for alt in alts:
        if not (isinstance(alt, type) and issubclass(alt, Entity) and alt is not Entity):
            raise ModelError(f"{where}: role players must be Entity subclasses, got {alt!r}")
    if marker.kind is FieldKind.SUBJECT and cardinality is not Cardinality.ONE:
        raise ModelError(f"{where}: a Subject identifies the timeline, so it must be exactly one entity")
    return FieldInfo(name, declared_label(owner, name), marker.kind, cardinality, owner, players=tuple(alts))


def _coerce_one(field: FieldInfo, value: Any, where: str) -> Any:
    if not field.is_role:
        assert field.value_type is not None
        return coerce_value(value, field.value_type, where)
    try:
        ref = to_ref(value)
    except TypeError as e:
        raise InvalidFactError(f"{where}: {e}") from None
    if not issubclass(ref.type, field.players):
        allowed = " | ".join(p.__name__ for p in field.players)
        raise InvalidFactError(f"{where}: expected a {allowed}, got {ref!r}")
    return ref


def _coerce_field(field: FieldInfo, value: Any, owner: str) -> Any:
    where = f"{owner}.{field.python_name}"
    if value is _MISSING:
        if field.cardinality is Cardinality.ONE:
            raise InvalidFactError(f"{where} is required")
        return None if field.cardinality is Cardinality.OPTIONAL else ()
    if field.cardinality is not Cardinality.MANY:
        if value is not None:
            return _coerce_one(field, value, where)
        if field.cardinality is Cardinality.OPTIONAL:
            return None
        raise InvalidFactError(f"{where} is required")
    if isinstance(value, (str, bytes)) or not isinstance(value, Iterable):
        raise InvalidFactError(f"{where}: expected a list, got {value!r}")
    out: list[Any] = []
    for item in value:
        coerced = _coerce_one(field, item, where)
        if coerced not in out:  # TypeDB ownership has set semantics
            out.append(coerced)
    return tuple(out)


def stored_value(field: FieldInfo, values: Sequence[Any]) -> Any:
    """A field's value from the values stored for it: the list itself, its one value, or None."""
    if field.cardinality is Cardinality.MANY:
        return values
    return values[0] if values else None


# --------------------------------------------------------------------------- shared base

class _Record:
    """What entities and facts have in common: declared fields, validated, immutable values."""

    __label__: ClassVar[str]
    _fields_cache: ClassVar[dict[str, FieldInfo] | None] = None

    def __init_subclass__(cls, *, label: str | None = None, **kwargs: Any):
        super().__init_subclass__(**kwargs)
        if _Record in cls.__bases__:
            return  # Entity and Fact themselves
        cls.__label__ = label or class_label(cls.__name__)
        cls._fields_cache = None
        with contextlib.suppress(NameError):  # a forward reference; resolved on first use
            cls.fields()

    @classmethod
    def fields(cls) -> dict[str, FieldInfo]:
        cached = cls.__dict__.get("_fields_cache")
        if cached is None:
            cached = cls._collect_fields()
            cls._fields_cache = cached
        return cached

    @classmethod
    def _collect_fields(cls) -> dict[str, FieldInfo]:
        raise NotImplementedError

    def __init__(self, **values: Any):
        cls = type(self)
        fields = cls.fields()
        unknown = set(values) - set(fields)
        if unknown:
            raise InvalidFactError(f"{cls.__name__} has no field(s) {sorted(unknown)}")
        for name, f in fields.items():
            object.__setattr__(self, name, _coerce_field(f, values.get(name, _MISSING), cls.__name__))

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError(f"{type(self).__name__} instances are immutable")

    def __delattr__(self, name: str) -> None:
        raise AttributeError(f"{type(self).__name__} instances are immutable")

    def _values(self) -> dict[str, Any]:
        return {n: getattr(self, n) for n in type(self).fields()}

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Record) and type(self) is type(other) and self._values() == other._values()

    def __hash__(self) -> int:
        return hash((type(self), tuple(self._values().items())))

    def __repr__(self) -> str:
        args = ", ".join(f"{k}={v!r}" for k, v in self._values().items())
        return f"{type(self).__name__}({args})"


# --------------------------------------------------------------------------- entities

class Entity(_Record):
    """Base class for entities. Entities are not temporal: their attributes are overwritten in place."""

    __abstract__: ClassVar[bool] = True

    def __init_subclass__(cls, *, abstract: bool = False, label: str | None = None, **kwargs: Any):
        cls.__abstract__ = abstract
        super().__init_subclass__(label=label, **kwargs)

    @classmethod
    def _collect_fields(cls) -> dict[str, FieldInfo]:
        fields: dict[str, FieldInfo] = {}
        for klass in reversed(cls.__mro__):
            if not (isinstance(klass, type) and issubclass(klass, Entity)) or klass is Entity:
                continue
            for name, tp in own_annotations(klass).items():
                where = f"{klass.__name__}.{name}"
                check_name(klass, name)
                if isinstance(tp, Marker):
                    if tp.kind is not FieldKind.KEY:
                        raise ModelError(f"{where}: {tp.kind.marker_name}[...] belongs on a Fact, not an Entity")
                    fields[name] = attribute_field(klass, name, tp.arg, where, kind=FieldKind.KEY)
                else:
                    fields[name] = attribute_field(klass, name, tp, where)
        keys = [f for f in fields.values() if f.kind is FieldKind.KEY]
        if len(keys) > 1:
            raise ModelError(f"{cls.__name__}: has {len(keys)} keys; only one is supported")
        if not keys and not cls.__abstract__:
            raise ModelError(f"{cls.__name__}: needs a Key[...] attribute so facts can refer to it")
        check_labels_unique(cls, fields)
        return fields

    @classmethod
    def key_field(cls) -> FieldInfo:
        for f in cls.fields().values():
            if f.kind is FieldKind.KEY:
                return f
        raise ModelError(f"{cls.__name__} has no key")

    @classmethod
    def supertype(cls) -> type[Entity] | None:
        for base in cls.__bases__:
            if issubclass(base, Entity) and base is not Entity:
                return base
        return None

    @classmethod
    def ref(cls: type[E], key: Any) -> Ref[E]:
        if cls.__abstract__:
            raise ModelError(f"{cls.__name__} is abstract; refer to an entity by its concrete type")
        f = cls.key_field()
        assert f.value_type is not None
        return Ref(cls, coerce_value(key, f.value_type, f"{cls.__name__}.{f.python_name}"))

    def __init__(self, **values: Any):
        if type(self).__abstract__:
            raise InvalidFactError(f"{type(self).__name__} is abstract and can't be instantiated")
        super().__init__(**values)


# --------------------------------------------------------------------------- facts

F = TypeVar("F", bound="Fact")


class Fact(_Record):
    """Base class for bitemporal facts. Each concrete subclass becomes a subtype of ``bitemporal-fact``."""

    def __init_subclass__(cls, *, label: str | None = None, **kwargs: Any):
        if any(issubclass(b, Fact) and b is not Fact for b in cls.__bases__):
            raise ModelError(f"{cls.__name__}: subclassing a fact type isn't supported yet")
        if (label or class_label(cls.__name__)) == BASE_FACT_LABEL:
            raise ModelError(f"{cls.__name__}: '{BASE_FACT_LABEL}' is reserved")
        super().__init_subclass__(label=label, **kwargs)

    @classmethod
    def _collect_fields(cls) -> dict[str, FieldInfo]:
        fields: dict[str, FieldInfo] = {}
        for name, tp in own_annotations(cls).items():
            where = f"{cls.__name__}.{name}"
            check_name(cls, name)
            if isinstance(tp, Marker):
                if tp.kind is FieldKind.KEY:
                    raise ModelError(f"{where}: facts can't have a Key; identity comes from Subject roles")
                f = _role_field(cls, name, tp, where)
                if f.label == SUBJECT_ROLE:
                    raise ModelError(f"{where}: the role name '{SUBJECT_ROLE}' is reserved")
            else:
                f = attribute_field(cls, name, tp, where)
            fields[name] = f
        if not any(f.kind is FieldKind.SUBJECT for f in fields.values()):
            raise ModelError(f"{cls.__name__}: a fact needs at least one Subject[...] role to identify it")
        check_labels_unique(cls, fields)
        return fields

    @classmethod
    def subject_fields(cls) -> dict[str, FieldInfo]:
        return {n: f for n, f in cls.fields().items() if f.kind is FieldKind.SUBJECT}

    @classmethod
    def content_fields(cls) -> dict[str, FieldInfo]:
        return {n: f for n, f in cls.fields().items() if f.kind is not FieldKind.SUBJECT}

    def referenced_entities(self) -> list[Ref[Any]]:
        """Every entity the fact refers to, in field order."""
        refs = []
        for name, f in type(self).fields().items():
            if f.is_role:
                value = getattr(self, name)
                refs += list(value) if f.cardinality is Cardinality.MANY else ([value] if value is not None else [])
        return refs

    def subjects(self) -> dict[str, Ref[Any]]:
        return {n: getattr(self, n) for n in type(self).subject_fields()}

    def content(self) -> dict[str, Any]:
        return {n: getattr(self, n) for n in type(self).content_fields()}


Subjects = Mapping[str, Ref[Any]]
"""A timeline's identifying role players, by subject field name."""

Content = Mapping[str, Any]
"""A fact's non-identifying field values, by field name."""


@dataclass(frozen=True)
class TimelineKey:
    """What identifies one timeline: a fact type and its subject role players."""
    fact_type: type[Fact]
    subjects: Subjects

    def __repr__(self) -> str:
        subjects = ", ".join(f"{name}={ref!r}" for name, ref in self.subjects.items())
        return f"{self.fact_type.__name__}({subjects})"


def coerce_subjects(fact_type: type[Fact], subjects: Mapping[str, Any]) -> dict[str, Ref[Any]]:
    """Validate the identifying role players of one timeline."""
    expected = fact_type.subject_fields()
    if set(subjects) != set(expected):
        missing, extra = set(expected) - set(subjects), set(subjects) - set(expected)
        detail = "; ".join(filter(None, [
            f"missing {sorted(missing)}" if missing else "",
            f"not subjects: {sorted(extra)}" if extra else "",
        ]))
        raise InvalidFactError(f"{fact_type.__name__} timelines are identified by {sorted(expected)} ({detail})")
    return {n: _coerce_field(f, subjects[n], fact_type.__name__) for n, f in expected.items()}


def coerce_content(fact_type: type[Fact], content: Content, *, partial: bool) -> dict[str, Any]:
    """Validate content fields. With ``partial``, only the given fields (a patch)."""
    fields = fact_type.content_fields()
    unknown = set(content) - set(fields)
    if unknown:
        subjects = unknown & set(fact_type.subject_fields())
        hint = f" ({sorted(subjects)} identify the timeline and can't be changed)" if subjects else ""
        raise InvalidFactError(f"{fact_type.__name__} has no content field(s) {sorted(unknown)}{hint}")
    names = content if partial else fields
    return {n: _coerce_field(fields[n], content.get(n, _MISSING), fact_type.__name__) for n in names}
