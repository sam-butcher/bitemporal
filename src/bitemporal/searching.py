"""Reads across timelines (design §5.5): finding facts, everything about an entity, how belief about a
fact type changed between two system times, and everything one system time recorded."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any

from typedb.driver import TransactionType

from . import queries
from ._context import Context
from .filters import Condition, resolve
from .reading import VersionReader
from .records import Entity, Fact, FactT, Ref, coerce_filters, to_ref
from .results import BeliefChange, Revision, Version
from .values import utc_instant


def find(context: Context, fact_type: type[FactT], *, valid_at: datetime, known_at: datetime | None,
         filters: Mapping[str, Any], where: Condition | None, match: str | None) -> list[Version[FactT]]:
    """The versions of ``fact_type`` that hold at ``valid_at`` (as believed at ``known_at``, or now)
    and pass every filter: field values, ``where=`` comparisons, and a raw ``match=`` pattern on ``$f``."""
    patterns = _field_filter_patterns(context, fact_type, filters)
    if where is not None:
        patterns += [queries.comparison_pattern(comparison) for comparison in resolve(fact_type, where)]
    if match is not None:
        patterns.append(match)
    patterns.append(queries.holds_pattern(utc_instant(valid_at, "valid_at"), _optional_instant(known_at, "known_at")))
    return _in_order(_read(context, [fact_type], patterns))


def facts_about(context: Context, entity: Entity | Ref[Any], *, known_at: datetime | None,
                valid_at: datetime | None = None) -> list[Version[Any]]:
    """Every version believed at ``known_at`` (or now) of every fact the entity plays a role in. With
    ``valid_at``, only the versions that hold then."""
    ref = to_ref(entity)
    context.model.check_entity(ref.type)
    known = _optional_instant(known_at, "known_at")
    belief = (queries.believed_pattern(known) if valid_at is None
              else queries.holds_pattern(utc_instant(valid_at, "valid_at"), known))
    return _in_order(_read(context, _fact_types_involving(context, ref.type),
                           [queries.involves_entity_pattern(ref), belief]))


def diff(context: Context, fact_type: type[Fact], *, valid_at: datetime, then: datetime,
         now: datetime | None) -> list[BeliefChange[Any]]:
    """For each timeline of ``fact_type`` whose fact at ``valid_at`` differs between what was believed
    at ``then`` and what is believed at ``now`` (or currently): the version under each belief, or None."""
    valid_instant = utc_instant(valid_at, "valid_at")
    before = _by_timeline(_read(context, [fact_type], [
        queries.holds_pattern(valid_instant, utc_instant(then, "known_at"))]))
    after = _by_timeline(_read(context, [fact_type], [
        queries.holds_pattern(valid_instant, _optional_instant(now, "known_at"))]))
    differing = []
    for timeline in sorted(before.keys() | after.keys(), key=repr):
        then_version, now_version = before.get(timeline), after.get(timeline)
        if _fact_of(then_version) != _fact_of(now_version):
            differing.append((then_version, now_version))
    return differing


def changes(context: Context, system_at: datetime) -> Revision:
    """Every version closed or opened at exactly ``system_at``, across the model's fact types."""
    at = utc_instant(system_at, "system_at")
    recorded = _read(context, context.model.facts.values(), [queries.recorded_at_pattern(at)])
    return Revision(at,
                    superseded=_in_order(version for version in recorded if version.system.end == at),
                    asserted=_in_order(version for version in recorded if version.system.start == at))


def _field_filter_patterns(context: Context, fact_type: type[Fact], filters: Mapping[str, Any]) -> list[str]:
    fields = fact_type.fields()
    patterns = []
    for name, value in coerce_filters(fact_type, filters).items():
        if fields[name].is_role:
            context.model.check_entity(value.type)
        patterns.append(queries.field_equals_pattern(fields[name], value))
    return patterns


def _fact_types_involving(context: Context, entity_type: type[Entity]) -> list[type[Fact]]:
    """The model's fact types with a role that ``entity_type`` can play."""
    return [fact_type for fact_type in context.model.facts.values()
            if any(issubclass(entity_type, field.players)
                   for field in fact_type.fields().values() if field.is_role)]


def _read(context: Context, fact_types: Iterable[type[FactT]], patterns: Sequence[str]) -> list[Version[FactT]]:
    """The versions of each fact type that pass every pattern, read in one transaction."""
    with context.transaction(TransactionType.READ) as tx:
        reader = VersionReader(tx, context.model)
        return [version for fact_type in fact_types for version in reader.read(fact_type, patterns)]


def _timeline_of(version: Version[Any]) -> tuple[type[Fact], frozenset[tuple[str, Ref[Any]]]]:
    return type(version.fact), frozenset(version.fact.subjects().items())


def _by_timeline(versions: Iterable[Version[Any]]) -> dict[Any, Version[Any]]:
    return {_timeline_of(version): version for version in versions}


def _fact_of(version: Version[Any] | None) -> Fact | None:
    return None if version is None else version.fact


def _in_order(versions: Iterable[Version[FactT]]) -> list[Version[FactT]]:
    """Versions in a stable order: by fact type, then timeline, then valid time."""
    return sorted(versions, key=lambda version: (type(version.fact).typeql_label,
                                                 repr(sorted(version.fact.subjects().items(), key=repr)),
                                                 version.valid.start))


def _optional_instant(value: datetime | None, name: str) -> datetime | None:
    return None if value is None else utc_instant(value, name)
