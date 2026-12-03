"""Reads across timelines (design §5.5): finding facts, everything about an entity, how belief about a
fact type changed between two system times, and everything one system time recorded."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime
from typing import Any

from . import _queries
from ._coercion import coerce_filters
from ._context import Context
from ._errors import InvalidFactError
from ._filters import Condition, resolve
from ._interval import Interval
from ._reading import open_reader, read_versions
from ._records import Entity, Fact, FactT, Ref, TimelineKey, to_ref
from ._results import BeliefChange, Revision, Version
from ._values import optional_utc_instant, utc_instant


def find(context: Context, fact_type: type[FactT], *, valid_at: datetime | None, valid_during: Interval | None,
         known_at: datetime | None, filters: Mapping[str, Any], where: Condition | None,
         match: str | None) -> list[Version[FactT]]:
    """The versions of ``fact_type`` that hold at ``valid_at``, or overlap ``valid_during``, as believed at
    ``known_at`` (or now), and pass every filter: field values, ``where=`` comparisons, and a raw ``match=``
    pattern on ``$f``."""
    patterns = _field_filter_patterns(context, fact_type, filters)
    if where is not None:
        patterns += [_queries.comparison_pattern(comparison) for comparison in resolve(fact_type, where)]
    if match is not None:
        patterns.append(match)
    patterns += _valid_time_patterns(valid_at, valid_during, optional_utc_instant(known_at, "known_at"))
    return _in_order(read_versions(context, [fact_type], patterns))


def _valid_time_patterns(valid_at: datetime | None, valid_during: Interval | None,
                         known: datetime | None) -> list[str]:
    if (valid_at is None) == (valid_during is None):
        raise InvalidFactError("pass exactly one of valid_at and valid_during")
    if valid_at is not None:
        return [_queries.holds_pattern(utc_instant(valid_at, "valid_at"), known)]
    if not isinstance(valid_during, Interval):
        raise InvalidFactError(f"valid_during must be an Interval, got {valid_during!r}")
    during = Interval(utc_instant(valid_during.start, "valid_during.start"),
                      optional_utc_instant(valid_during.end, "valid_during.end"))
    return [_queries.believed_pattern(known), _queries.valid_during_pattern(during)]


def facts_about(context: Context, entity: Entity | Ref[Any], *, known_at: datetime | None,
                valid_at: datetime | None = None) -> list[Version[Any]]:
    """Every version believed at ``known_at`` (or now) of every fact the entity plays a role in. With
    ``valid_at``, only the versions that hold then."""
    ref = to_ref(entity)
    context.model.check_entity(ref.type)
    known = optional_utc_instant(known_at, "known_at")
    belief = (_queries.believed_pattern(known) if valid_at is None
              else _queries.holds_pattern(utc_instant(valid_at, "valid_at"), known))
    return _in_order(read_versions(context, _fact_types_involving(context, ref.type),
                                   [_queries.involves_entity_pattern(ref), belief]))


def timelines(context: Context, fact_type: type[FactT]) -> list[TimelineKey[FactT]]:
    """Every timeline of ``fact_type`` with a version ever recorded, retracted ones included, in order."""
    return sorted({_timeline_of(version) for version in read_versions(context, [fact_type], [])})


def diff(context: Context, fact_type: type[Fact], *, valid_at: datetime, then: datetime,
         now: datetime | None) -> list[BeliefChange[Any]]:
    """For each timeline of ``fact_type`` whose fact at ``valid_at`` differs between what was believed
    at ``then`` and what is believed at ``now`` (or currently): the version under each belief, or None."""
    valid_instant = utc_instant(valid_at, "valid_at")
    then_belief = _queries.holds_pattern(valid_instant, utc_instant(then, "known_at"))
    now_belief = _queries.holds_pattern(valid_instant, optional_utc_instant(now, "known_at"))
    with open_reader(context) as reader:
        before = _by_timeline(reader.read(fact_type, [then_belief]))
        after = _by_timeline(reader.read(fact_type, [now_belief]))
    differing = []
    for timeline in sorted(before.keys() | after.keys()):
        then_version, now_version = before.get(timeline), after.get(timeline)
        if _fact_of(then_version) != _fact_of(now_version):
            differing.append((then_version, now_version))
    return differing


def changes(context: Context, system_at: datetime) -> Revision:
    """Every version closed or opened at exactly ``system_at``, across the model's fact types."""
    at = utc_instant(system_at, "system_at")
    recorded = read_versions(context, context.model.facts.values(), [_queries.recorded_at_pattern(at)])
    return next(iter(_revisions(recorded, lambda time: time == at)), Revision(at, (), ()))


def revisions(context: Context, since: datetime | None, until: datetime | None) -> list[Revision]:
    """One :class:`Revision` for each system time in ``[since, until)`` at which a version of one of the
    model's fact types was opened or closed, in time order. Either bound may be None, for no bound."""
    start, end = optional_utc_instant(since, "since"), optional_utc_instant(until, "until")
    if start is not None and end is not None and end <= start:
        raise InvalidFactError(f"until {end.isoformat()} must be after since {start.isoformat()}")
    recorded = read_versions(context, context.model.facts.values(), [_queries.recorded_during_pattern(start, end)])
    return _revisions(recorded, lambda time: (start is None or start <= time) and (end is None or time < end))


def _revisions(recorded: Iterable[Version[Any]], is_wanted: Callable[[datetime], bool]) -> list[Revision]:
    """The versions grouped by the system times, among those ``is_wanted``, at which they were opened or closed."""
    superseded: defaultdict[datetime, list[Version[Any]]] = defaultdict(list)
    asserted: defaultdict[datetime, list[Version[Any]]] = defaultdict(list)
    for version in recorded:
        if is_wanted(version.system.start):
            asserted[version.system.start].append(version)
        if version.system.end is not None and is_wanted(version.system.end):
            superseded[version.system.end].append(version)
    return [Revision(at, tuple(_in_order(superseded[at])), tuple(_in_order(asserted[at])))
            for at in sorted(superseded.keys() | asserted.keys())]


def _field_filter_patterns(context: Context, fact_type: type[Fact], filters: Mapping[str, Any]) -> list[str]:
    fields = fact_type.fields()
    patterns = []
    for name, value in coerce_filters(fact_type, filters).items():
        if fields[name].is_role:
            context.model.check_entity(value.type)
        patterns.append(_queries.field_equals_pattern(fields[name], value))
    return patterns


def _fact_types_involving(context: Context, entity_type: type[Entity]) -> list[type[Fact]]:
    """The model's fact types with a role that ``entity_type`` can play."""
    return [fact_type for fact_type in context.model.facts.values()
            if any(issubclass(entity_type, field.players)
                   for field in fact_type.fields().values() if field.is_role)]


def _timeline_of(version: Version[FactT]) -> TimelineKey[FactT]:
    return TimelineKey(type(version.fact), version.fact.identity())


def _by_timeline(versions: Iterable[Version[FactT]]) -> dict[TimelineKey[FactT], Version[FactT]]:
    """Versions that hold at one valid time, at most one per timeline, keyed by their timeline."""
    return {_timeline_of(version): version for version in versions}


def _fact_of(version: Version[Any] | None) -> Fact | None:
    return None if version is None else version.fact


def _in_order(versions: Iterable[Version[FactT]]) -> list[Version[FactT]]:
    """Versions in a stable order: by timeline, then valid time."""
    return sorted(versions, key=lambda version: (_timeline_of(version), version.valid.start))
