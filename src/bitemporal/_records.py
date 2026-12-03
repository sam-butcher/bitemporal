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
import functools
import typing
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any, ClassVar, Generic, TypeVar

from ._edits import SequenceEdit
from ._errors import InvalidFactError, ModelError
from ._fields import (
    KEYWORD_ARGUMENT_NAMES,
    SUBJECT_ROLE,
    Cardinality,
    FieldInfo,
    FieldKind,
    ParsedAnnotation,
    attribute_field,
    check_labels_unique,
    class_label,
    declared_label,
    own_annotations,
    parse_annotation,
    union_members,
)
from ._values import coerce_value
from .tql import FragmentsDescriptor

if TYPE_CHECKING:
    from ._fact_base import FactBase

# --------------------------------------------------------------------------- references

EntityT = TypeVar("EntityT", bound="Entity")


@functools.total_ordering
@dataclass(frozen=True)
class Ref(Generic[EntityT]):
    """A reference to an entity by its concrete type and key value. Refs sort by type label, then key."""
    type: type[EntityT]
    key: Any

    def __repr__(self) -> str:
        return f"{self.type.__name__}.ref({self.key!r})"

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, Ref):
            return NotImplemented
        return (self.type.typeql_label, self.key) < (other.type.typeql_label, other.key)


T = TypeVar("T")

Key = Annotated[T, FieldKind.KEY]
"""``Key[T]``: the entity's ``@key`` attribute. Entities only."""

FactId = Annotated[T, FieldKind.FACT_ID]
"""``FactId[T]``: an id that identifies the fact's timeline, for facts that no combination of role players
identifies. Facts only, in place of ``Subject`` roles. Every version of the timeline has the same id."""

Subject = Annotated[Ref[EntityT], FieldKind.SUBJECT]
"""``Subject[E]``: a role that identifies the fact's timeline. Facts only. Its value is a ``Ref[E]``."""

Role = Annotated[Ref[EntityT], FieldKind.ROLE]
"""``Role[E]``, ``Role[A | B]``, ``Role[E] | None``, ``Sequence[Role[E]]``: a versioned role. Facts only.
Its value is a ``Ref[E]`` (or None, or a sequence of them)."""


def to_ref(value: Any) -> Ref[Any]:
    if isinstance(value, Ref):
        return value
    if isinstance(value, Entity):
        return Ref(type(value), getattr(value, type(value).key_field().python_name))
    raise TypeError(f"expected an entity or a Ref, got {value!r}")


# --------------------------------------------------------------------------- field values

_MISSING: Any = object()


def _entity_field(owner: type, name: str, annotation: Any) -> FieldInfo:
    field_path = f"{owner.__name__}.{name}"
    _check_name(owner, name)
    parsed = parse_annotation(annotation, field_path)
    if parsed.kind not in (FieldKind.KEY, FieldKind.ATTRIBUTE):
        raise ModelError(f"{field_path}: {parsed.kind.marker_name}[...] belongs on a Fact, not an Entity")
    return attribute_field(owner, name, parsed, field_path)


def _fact_field(owner: type, name: str, annotation: Any) -> FieldInfo:
    field_path = f"{owner.__name__}.{name}"
    _check_name(owner, name)
    parsed = parse_annotation(annotation, field_path)
    if parsed.kind is FieldKind.KEY:
        raise ModelError(f"{field_path}: facts can't have a Key; identity comes from Subject roles or a FactId")
    if parsed.kind.is_role:
        return _role_field(owner, name, parsed, field_path)
    return attribute_field(owner, name, parsed, field_path)


def is_reserved_field_name(name: str) -> bool:
    """Whether ``name`` is a keyword argument of the public API, or an attribute every entity or fact has,
    such as ``content()``: a field of that name would hide it."""
    return name in KEYWORD_ARGUMENT_NAMES or name in _record_attributes()


@functools.cache
def _record_attributes() -> frozenset[str]:
    return frozenset({"typeql_label", *(name for base in (Entity, Fact) for name in dir(base)
                                        if not name.startswith("_"))})


def _check_name(owner: type, name: str) -> None:
    if is_reserved_field_name(name):
        raise ModelError(f"{owner.__name__}.{name}: '{name}' is reserved by the library")


def _role_field(owner: type, name: str, parsed: ParsedAnnotation, field_path: str) -> FieldInfo:
    if parsed.kind is FieldKind.SUBJECT and parsed.cardinality is not Cardinality.ONE:
        raise ModelError(f"{field_path}: a Subject identifies the timeline, so it must be exactly one entity")
    players = _role_players(parsed, field_path)
    label = declared_label(owner, name)
    if label == SUBJECT_ROLE:
        raise ModelError(f"{field_path}: the role name '{SUBJECT_ROLE}' is reserved")
    return FieldInfo(name, label, parsed.kind, parsed.cardinality, owner, players=players)


def _role_players(parsed: ParsedAnnotation, field_path: str) -> tuple[type[Entity], ...]:
    """The entity types in ``Role[A | B]``: the arguments of the ``Ref[A | B]`` the marker wraps."""
    marker = parsed.kind.marker_name
    (players_annotation,) = typing.get_args(parsed.element_type)
    players = union_members(players_annotation)
    for player in players:
        if player is type(None) or typing.get_origin(player) is not None:
            raise ModelError(f"{field_path}: None and sequences go outside the marker: "
                             f"{marker}[E] | None or Sequence[{marker}[E]]")
        if not (isinstance(player, type) and issubclass(player, Entity) and player is not Entity):
            raise ModelError(f"{field_path}: role players must be Entity subclasses, got {player!r}")
    return players


def _coerce_one(field: FieldInfo, value: Any, field_path: str) -> Any:
    if not field.is_role:
        assert field.value_type is not None
        return coerce_value(value, field.value_type, field_path)
    try:
        ref = to_ref(value)
    except TypeError as error:
        raise InvalidFactError(f"{field_path}: {error}") from None
    if not issubclass(ref.type, field.players):
        allowed = " | ".join(player.__name__ for player in field.players)
        raise InvalidFactError(f"{field_path}: expected a {allowed}, got {ref!r}")
    return ref


def _coerce_field(field: FieldInfo, value: Any, owner_name: str) -> Any:
    field_path = f"{owner_name}.{field.python_name}"
    absent = value is _MISSING or value is None
    if field.cardinality is Cardinality.ONE:
        if absent:
            raise InvalidFactError(f"{field_path} is required")
        return _coerce_one(field, value, field_path)
    if field.cardinality is Cardinality.OPTIONAL:
        return None if absent else _coerce_one(field, value, field_path)
    return () if value is _MISSING else _coerce_many(field, value, field_path)


def _coerce_many(field: FieldInfo, values: Any, field_path: str) -> tuple[Any, ...]:
    """A sequence's distinct elements, sorted: TypeDB stores them as a set, and reads them back sorted."""
    if isinstance(values, (str, bytes)) or not isinstance(values, Iterable):
        raise InvalidFactError(f"{field_path}: expected a list, got {values!r}")
    return tuple(sorted({_coerce_one(field, item, field_path) for item in values}))


def stored_value(field: FieldInfo, values: Sequence[Any]) -> Any:
    """A field's value from the values stored for it: the list itself, its one value, or None."""
    if field.cardinality is Cardinality.MANY:
        return values
    return values[0] if values else None


# --------------------------------------------------------------------------- shared base

class _Record:
    """What entities and facts have in common: declared fields, validated, immutable values."""

    typeql_label: ClassVar[str]
    _fields_cache: ClassVar[dict[str, FieldInfo] | None] = None

    def __init_subclass__(cls, *, label: str | None = None, **kwargs: Any):
        super().__init_subclass__(**kwargs)
        is_entity_or_fact_base = _Record in cls.__bases__
        if is_entity_or_fact_base:
            return
        cls.typeql_label = label or class_label(cls.__name__)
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
        for name, field in fields.items():
            object.__setattr__(self, name, _coerce_field(field, values.get(name, _MISSING), cls.__name__))

    def __setattr__(self, name: str, value: Any) -> None:
        self._reject_mutation()

    def __delattr__(self, name: str) -> None:
        self._reject_mutation()

    def _reject_mutation(self) -> None:
        raise AttributeError(f"{type(self).__name__} instances are immutable")

    def _values(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in type(self).fields()}

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Record) and type(self) is type(other) and self._values() == other._values()

    def __hash__(self) -> int:
        return hash((type(self), tuple(self._values().items())))

    def __repr__(self) -> str:
        args = ", ".join(f"{name}={value!r}" for name, value in self._values().items())
        return f"{type(self).__name__}({args})"


# --------------------------------------------------------------------------- entities

class Entity(_Record):
    """Base class for entities. Entities are not temporal: their attributes are overwritten in place."""

    is_abstract: ClassVar[bool] = True

    def __init_subclass__(cls, *, abstract: bool = False, label: str | None = None, **kwargs: Any):
        cls.is_abstract = abstract
        super().__init_subclass__(label=label, **kwargs)

    @classmethod
    def _collect_fields(cls) -> dict[str, FieldInfo]:
        fields: dict[str, FieldInfo] = {}
        entity_classes = [c for c in reversed(cls.__mro__) if issubclass(c, Entity) and c is not Entity]
        for declaring_class in entity_classes:
            for name, annotation in own_annotations(declaring_class).items():
                fields[name] = _entity_field(declaring_class, name, annotation)
        keys = [field for field in fields.values() if field.kind is FieldKind.KEY]
        if len(keys) > 1:
            raise ModelError(f"{cls.__name__}: has {len(keys)} keys; only one is supported")
        if not keys and not cls.is_abstract:
            raise ModelError(f"{cls.__name__}: needs a Key[...] attribute so facts can refer to it")
        check_labels_unique(cls, fields)
        return fields

    @classmethod
    def key_field(cls) -> FieldInfo:
        for field in cls.fields().values():
            if field.kind is FieldKind.KEY:
                return field
        raise ModelError(f"{cls.__name__} has no key")

    @classmethod
    def supertype(cls) -> type[Entity] | None:
        for base in cls.__bases__:
            if issubclass(base, Entity) and base is not Entity:
                return base
        return None

    @classmethod
    def ref(cls: type[EntityT], key: Any) -> Ref[EntityT]:
        if cls.is_abstract:
            raise ModelError(f"{cls.__name__} is abstract; refer to an entity by its concrete type")
        field = cls.key_field()
        assert field.value_type is not None
        return Ref(cls, coerce_value(key, field.value_type, f"{cls.__name__}.{field.python_name}"))

    def __init__(self, **values: Any):
        if type(self).is_abstract:
            raise InvalidFactError(f"{type(self).__name__} is abstract and can't be instantiated")
        super().__init__(**values)


# --------------------------------------------------------------------------- facts

FactT = TypeVar("FactT", bound="Fact")


def _check_identity(fact_type: type, fields: dict[str, FieldInfo]) -> None:
    """A fact is identified by Subject roles, or by one FactId and no Subjects. A FactId fact needs a role
    that is always filled: TypeDB doesn't keep a relation with no role players."""
    kinds = [field.kind for field in fields.values()]
    fact_ids = kinds.count(FieldKind.FACT_ID)
    if fact_ids == 0 and FieldKind.SUBJECT not in kinds:
        raise ModelError(f"{fact_type.__name__}: a fact needs Subject[...] roles or a FactId[...] to identify it")
    if fact_ids > 1:
        raise ModelError(f"{fact_type.__name__}: a fact can have only one FactId")
    if fact_ids and FieldKind.SUBJECT in kinds:
        raise ModelError(f"{fact_type.__name__}: a fact is identified by Subject roles or by a FactId, not both")
    if fact_ids and not any(field.kind is FieldKind.ROLE and field.cardinality is Cardinality.ONE
                            for field in fields.values()):
        raise ModelError(f"{fact_type.__name__}: a FactId fact needs a required Role[...]; TypeDB doesn't keep a "
                         f"relation with no role players")


class Fact(_Record):
    """Base class for bitemporal facts. Each concrete subclass becomes a subtype of ``bitemporal-fact``."""

    tql: ClassVar[FragmentsDescriptor] = FragmentsDescriptor()
    """TypeQL fragments about this fact type, for writing your own queries: ``Employment.tql.holds_at(...)``."""

    @staticmethod
    def from_schema(fact_base: FactBase, label: str) -> type[Fact]:
        """The fact type with TypeQL label ``label`` in ``fact_base``: its model's class, or else one built
        from the database's schema and kept in the fact base's model. Raises :class:`SchemaMismatchError`
        if the type isn't one this library could have defined."""
        return fact_base._ctx.fact_type(label)

    def __init_subclass__(cls, *, label: str | None = None, **kwargs: Any):
        if any(issubclass(b, Fact) and b is not Fact for b in cls.__bases__):
            raise ModelError(f"{cls.__name__}: subclassing a fact type isn't supported yet")
        super().__init_subclass__(label=label, **kwargs)

    @classmethod
    def _collect_fields(cls) -> dict[str, FieldInfo]:
        fields = {name: _fact_field(cls, name, annotation) for name, annotation in own_annotations(cls).items()}
        _check_identity(cls, fields)
        check_labels_unique(cls, fields)
        return fields

    @classmethod
    def identity_fields(cls) -> dict[str, FieldInfo]:
        """The fields that identify a timeline: its subjects, or its FactId."""
        return {name: field for name, field in cls.fields().items() if field.kind.is_identity}

    @classmethod
    def content_fields(cls) -> dict[str, FieldInfo]:
        return {name: field for name, field in cls.fields().items() if not field.kind.is_identity}

    def identity(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in type(self).identity_fields()}

    def content(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in type(self).content_fields()}


Identity = Mapping[str, Any]
"""What identifies a timeline: its identity fields' values, by field name."""

Content = Mapping[str, Any]
"""A fact's non-identifying field values, by field name."""


@dataclass(frozen=True)
class TimelineKey(Generic[FactT]):
    """What identifies one timeline: a fact type and its identity."""
    fact_type: type[FactT]
    identity: Identity

    def __hash__(self) -> int:
        return hash((self.fact_type, frozenset(self.identity.items())))

    def __repr__(self) -> str:
        identity = ", ".join(f"{name}={value!r}" for name, value in self.identity.items())
        return f"{self.fact_type.__name__}({identity})"


def referenced_entities(fact_type: type[Fact], content: Content) -> list[Ref[Any]]:
    """Every entity that ``content`` (coerced values or sequence edits, by field name) refers to, in field order."""
    refs: list[Ref[Any]] = []
    for name, field in fact_type.fields().items():
        value = content.get(name)
        if not field.is_role or value is None:
            continue
        if isinstance(value, SequenceEdit):
            refs += value.values
        else:
            refs += list(value) if field.cardinality is Cardinality.MANY else [value]
    return refs


def coerce_identity(fact_type: type[Fact], identity: Mapping[str, Any]) -> dict[str, Any]:
    """Validate what identifies one timeline: a value for each identity field, and nothing else."""
    expected = fact_type.identity_fields()
    if set(identity) != set(expected):
        missing, extra = set(expected) - set(identity), set(identity) - set(expected)
        detail = "; ".join(filter(None, [
            f"missing {sorted(missing)}" if missing else "",
            f"not identifying: {sorted(extra)}" if extra else "",
        ]))
        raise InvalidFactError(f"{fact_type.__name__} timelines are identified by {sorted(expected)} ({detail})")
    return {name: _coerce_field(field, identity[name], fact_type.__name__) for name, field in expected.items()}


def coerce_filters(fact_type: type[Fact], filters: Mapping[str, Any]) -> dict[str, Any]:
    """Validate a search's field filters: any of the fact's fields, each with one value. For a role
    that's an entity or ``Ref``; for a sequence field, one element that the sequence must contain."""
    fields = fact_type.fields()
    unknown = set(filters) - set(fields)
    if unknown:
        raise InvalidFactError(f"{fact_type.__name__} has no field(s) {sorted(unknown)}")
    coerced = {}
    for name, value in filters.items():
        field_path = f"{fact_type.__name__}.{name}"
        if value is None:
            raise InvalidFactError(f"{field_path}: filter on a value; None is not one")
        coerced[name] = _coerce_one(fields[name], value, field_path)
    return coerced


def coerce_content(fact_type: type[Fact], content: Content, *, partial: bool) -> dict[str, Any]:
    """Validate content fields. With ``partial``, only the given fields (a patch)."""
    fields = fact_type.content_fields()
    unknown = set(content) - set(fields)
    if unknown:
        identifying = unknown & set(fact_type.identity_fields())
        hint = f" ({sorted(identifying)} identify the timeline and can't be changed)" if identifying else ""
        raise InvalidFactError(f"{fact_type.__name__} has no content field(s) {sorted(unknown)}{hint}")
    names = content if partial else fields
    return {name: _coerce_content_value(fields[name], content.get(name, _MISSING), fact_type.__name__, partial)
            for name in names}


def _coerce_content_value(field: FieldInfo, value: Any, owner_name: str, partial: bool) -> Any:
    if not isinstance(value, SequenceEdit):
        return _coerce_field(field, value, owner_name)
    field_path = f"{owner_name}.{field.python_name}"
    if not partial:
        raise InvalidFactError(f"{field_path}: {type(value).__name__} edits a sequence, so it can only be patched")
    if field.cardinality is not Cardinality.MANY:
        raise InvalidFactError(f"{field_path}: {type(value).__name__} only applies to a Sequence field")
    return value.with_values(_coerce_many(field, value.values, field_path))
