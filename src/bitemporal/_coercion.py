"""Checking the arguments that name a timeline, change its content, or filter a search, against a fact
type's fields: each value is coerced as the fact's own constructor would."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ._edits import SequenceEdit
from ._errors import InvalidFactError
from ._fields import Cardinality, FieldInfo
from ._records import MISSING, Content, Fact, Ref, coerce_field, coerce_many, coerce_one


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
    return {name: coerce_field(field, identity[name], fact_type.__name__) for name, field in expected.items()}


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
        coerced[name] = coerce_one(fields[name], value, field_path)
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
    return {name: _coerce_content_value(fields[name], content.get(name, MISSING), fact_type.__name__, partial)
            for name in names}


def _coerce_content_value(field: FieldInfo, value: Any, owner_name: str, partial: bool) -> Any:
    if not isinstance(value, SequenceEdit):
        return coerce_field(field, value, owner_name)
    field_path = f"{owner_name}.{field.python_name}"
    if not partial:
        raise InvalidFactError(f"{field_path}: {type(value).__name__} edits a sequence, so it can only be patched")
    if field.cardinality is not Cardinality.MANY:
        raise InvalidFactError(f"{field_path}: {type(value).__name__} only applies to a Sequence field")
    return value.with_values(coerce_many(field, value.values, field_path))
