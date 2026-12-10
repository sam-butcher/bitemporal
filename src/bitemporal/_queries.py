"""The TypeQL for reading and writing data, built from Python values, references and write plans.

The schema is elsewhere: the ``_schema`` package generates the ``define`` queries, and its ``typeql/``
holds the static base schema and functions.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from ._fields import (
    BASE_FACT_LABEL,
    LAST_WRITE_LABEL,
    SYSTEM_FROM,
    SYSTEM_TO,
    TIMELINE_KEY_LABEL,
    TIMELINE_LOCK_LABEL,
    VALID_FROM,
    VALID_TO,
    Cardinality,
    FieldInfo,
)

if TYPE_CHECKING:
    from ._filters import ResolvedComparison
    from ._interval import Interval
    from ._records import Entity, Fact, Ref, TimelineKey
    from ._splice import NewVersion

# --------------------------------------------------------------------------- values and entities


def literal(value: Any, value_type: type | None = None) -> str:
    """A TypeQL literal for ``value``, which has already been checked by :func:`~.values.coerce_value`.

    ``value_type`` picks the TypeQL type when Python's is ambiguous.
    """
    value_type = value_type or type(value)
    if value_type is bool:
        return "true" if value else "false"
    if value_type is str:
        return json.dumps(value, ensure_ascii=False)
    if value_type is int:
        return str(int(value))
    if value_type is float:
        text = format(Decimal(repr(float(value))), "f")
        return text if "." in text else text + ".0"
    if value_type is Decimal:
        return format(Decimal(value), "f") + "dec"
    if issubclass(value_type, datetime):
        text = value.astimezone(timezone.utc).replace(tzinfo=None).isoformat()
        return text + "Z"
    if issubclass(value_type, date):
        return value.isoformat()
    raise TypeError(f"no TypeQL literal for {value!r}")


def entity_pattern(variable: str, ref: Ref[Any]) -> str:
    key = ref.type.key_field()
    return f"{variable} isa {ref.type.typeql_label}, has {key.label} {literal(ref.key, key.value_type)};"


def insert_entity_query(entity: Entity) -> str:
    ownerships = _ownerships(entity, type(entity).fields().values())
    return f"insert $e isa {type(entity).typeql_label}" + "".join(f", {ownership}" for ownership in ownerships) + ";"


def delete_entity_attributes_query(ref: Ref[Any], labels: Sequence[str]) -> str:
    """Delete the entity's attributes of these types, and no others."""
    return (f"match\n  {entity_pattern('$e', ref)}\n  $e has $old; {_any_of_types('$old', labels)}\n"
            f"delete has $old of $e;")


def insert_entity_attributes_query(ref: Ref[Any], entity: Entity, fields: Iterable[FieldInfo]) -> str | None:
    """Give the existing entity ``ref`` the values ``entity`` has for ``fields``, or None if there are none."""
    ownerships = _ownerships(entity, fields)
    if not ownerships:
        return None
    return f"match\n  {entity_pattern('$e', ref)}\ninsert $e " + ", ".join(ownerships) + ";"


def _ownerships(entity: Entity, fields: Iterable[FieldInfo]) -> list[str]:
    return [f"has {field.label} {literal(value, field.value_type)}"
            for field in fields for value in _values_of(getattr(entity, field.python_name), field.cardinality)]


def entity_exists_query(ref: Ref[Any]) -> str:
    return f"match {entity_pattern('$e', ref)}"


def load_entity_query(ref: Ref[Any]) -> str:
    """Rows of ``$t`` (the entity's concrete type) and ``$a`` (each attribute it owns)."""
    return f"match\n  {entity_pattern('$e', ref)}\n  $e isa! $t, has $a;\nselect $t, $a;"


def _values_of(value: Any, cardinality: Cardinality) -> Sequence[Any]:
    if cardinality is Cardinality.MANY:
        return value
    return [] if value is None else [value]


# --------------------------------------------------------------------------- reading versions

VERSION_NAME = "f"
VERSION = f"${VERSION_NAME}"
"""The variable that every read binds to a version. A user's ``match=`` pattern names the fact with it too."""


def timeline_pattern(timeline: TimelineKey[Any], variable: str = VERSION) -> str:
    """Binds ``variable`` to every version (current or not) of the timeline: those with its subjects, or its
    FactId. The subjects are bound to ``$s0``, ``$s1`` and so on."""
    fields = timeline.fact_type.identity_fields()
    subjects = {f"$s{i}": (field, timeline.identity[name])
                for i, (name, field) in enumerate(fields.items()) if field.is_role}
    fact_ids = [f"has {field.label} {literal(timeline.identity[name], field.value_type)}"
                for name, field in fields.items() if not field.is_role]
    players = ", ".join(f"{field.label}: {variable}" for variable, (field, _) in subjects.items())
    links = [f"links ({players})"] if subjects else []
    version = ", ".join([f"{variable} isa! {timeline.fact_type.typeql_label}", *fact_ids, *links])
    return "\n  ".join([version + ";", *(entity_pattern(variable, ref) for variable, (_, ref) in subjects.items())])


def current_pattern() -> str:
    """The version is still believed: it has no system end."""
    return f"not {{ {VERSION} has {SYSTEM_TO} $system-to; }};"


def believed_at_pattern(known_at: datetime) -> str:
    """The version was believed at system time ``known_at``."""
    known = literal(known_at)
    return (f"{VERSION} has {SYSTEM_FROM} $system-from; $system-from <= {known}; "
            f"not {{ {VERSION} has {SYSTEM_TO} $system-to; $system-to <= {known}; }};")


def holds_at_pattern(valid_at: datetime, variable: str = VERSION) -> str:
    """The version holds at ``valid_at`` under current belief."""
    return f"true == holds-at({variable}, {literal(valid_at)});"


def holds_as_of_pattern(valid_at: datetime, known_at: datetime, variable: str = VERSION) -> str:
    """The version held at ``valid_at``, as believed at ``known_at``."""
    return f"true == holds-as-of({variable}, {literal(valid_at)}, {literal(known_at)});"


def is_fact_pattern(fact_type: type[Fact], variable: str) -> str:
    return f"{variable} isa {fact_type.typeql_label};"


def believed_pattern(known_at: datetime | None) -> str:
    """The version is believed now (``known_at=None``), or was believed at ``known_at``."""
    return current_pattern() if known_at is None else believed_at_pattern(known_at)


def valid_during_pattern(valid: Interval) -> str:
    """The version's valid time overlaps ``valid``."""
    before_end = f" ${VALID_FROM} < {literal(valid.end)};" if valid.end is not None else ""
    return (f"{VERSION} has {VALID_FROM} ${VALID_FROM};{before_end} "
            f"not {{ {VERSION} has {VALID_TO} ${VALID_TO}; ${VALID_TO} <= {literal(valid.start)}; }};")


def holds_pattern(valid_at: datetime, known_at: datetime | None) -> str:
    """The version holds at ``valid_at``, as believed now (``known_at=None``) or at ``known_at``."""
    return holds_at_pattern(valid_at) if known_at is None else holds_as_of_pattern(valid_at, known_at)


def field_equals_pattern(field: FieldInfo, value: Any) -> str:
    """The version's ``field`` has ``value``: a role played by that entity, or an attribute with that value.
    For a sequence field, ``value`` is one of its elements."""
    if field.is_role:
        return f"{VERSION} links ({field.label}: $player); {entity_pattern('$player', value)}"
    return f"{VERSION} has {field.label} {literal(value, field.value_type)};"


def comparison_pattern(comparison: ResolvedComparison) -> str:
    """The version has a value of the comparison's attribute that compares as required."""
    field = comparison.field
    return (f"{VERSION} has {field.label} $value; "
            f"$value {comparison.operator} {literal(comparison.value, field.value_type)};")


def involves_entity_pattern(ref: Ref[Any]) -> str:
    """The entity plays some role in the version."""
    return f"{VERSION} links ($player); {entity_pattern('$player', ref)}"


def recorded_at_pattern(at: datetime) -> str:
    """The version was opened or closed at exactly system time ``at``."""
    at_literal = literal(at)
    return f"{{ {VERSION} has {SYSTEM_FROM} {at_literal}; }} or {{ {VERSION} has {SYSTEM_TO} {at_literal}; }};"


def recorded_during_pattern(since: datetime | None, until: datetime | None) -> str:
    """The version was opened or closed at a system time in ``[since, until)``; either bound may be open."""
    bounds = "".join([f" $recorded >= {literal(since)};" if since is not None else "",
                      f" $recorded < {literal(until)};" if until is not None else ""])
    return (f"{{ {VERSION} has {SYSTEM_FROM} $recorded;{bounds} }} or "
            f"{{ {VERSION} has {SYSTEM_TO} $recorded;{bounds} }};")


def read_versions_query(fact_type: type[Fact], filter_patterns: Sequence[str],
                        player_key_labels: Sequence[str]) -> str:
    """Everything a read needs about each version of ``fact_type`` that passes every filter.

    Each filter is a pattern on ``$f`` and runs as its own stage, ending in ``select $f``, so the
    filters' other variables can't collide with each other or with the read. The type constraint shares
    the first filter's stage, so a selective first filter, such as a timeline's identity, drives the match
    rather than a scan of every version of the type. The read stage returns
    each version's attributes (timestamps included) as ``$attribute``, and for each role player its
    ``$role``, concrete ``$player-type`` and ``$player-key``. The two parts are independent ``try``
    blocks, so a version comes back as one row per pairing of an attribute with a role player, for the
    caller to de-duplicate. ``player_key_labels`` lists the key attributes of every entity type that
    can play one of the fact's roles; TypeDB rejects a pattern naming a key no player could own.
    """
    is_type = f"{VERSION} isa! {fact_type.typeql_label};"
    first, *rest = filter_patterns or [""]
    filters = [f"{is_type}\n  {first}".rstrip(), *rest]
    stages = [f"match\n  {pattern}\nselect {VERSION};" for pattern in filters]
    stages.append(f"match\n  try {{ {VERSION} has $attribute; }};\n"
                  f"  try {{ {VERSION} links ($role: $player); $player isa! $player-type, has $player-key; "
                  f"{_any_of_types('$player-key', player_key_labels)} }};\n"
                  f"select {VERSION}, $attribute, $role, $player-type, $player-key;")
    return "\n".join(stages)


def _any_of_types(variable: str, labels: Sequence[str]) -> str:
    if len(labels) == 1:
        return f"{variable} isa {labels[0]};"
    return " or ".join(f"{{ {variable} isa {label}; }}" for label in labels) + ";"


def latest_system_time_query(timeline: TimelineKey[Any]) -> str:
    """One row with ``$latest``, the latest ``system-from`` or ``system-to`` on any version of the timeline."""
    return (f"match\n  {timeline_pattern(timeline)}\n"
            f"  {{ {VERSION} has {SYSTEM_FROM} $time; }} or {{ {VERSION} has {SYSTEM_TO} $time; }};\n"
            f"reduce $latest = max($time);")


def overlapping_versions_query(timeline: TimelineKey[Any]) -> str:
    """Rows for each current version of the timeline that overlaps another. It matches within the timeline,
    rather than calling ``overlapping-current-facts``, which searches the whole database: on every write,
    that took time in proportion to the database's size. The overlap condition is the function's."""
    return (f"match\n  {timeline_pattern(timeline)}\n  {timeline_pattern(timeline, '$other')}\n"
            f"  not {{ {VERSION} is $other; }};\n"
            f"  not {{ {VERSION} has {SYSTEM_TO} $f-st; }}; not {{ $other has {SYSTEM_TO} $other-st; }};\n"
            f"  {VERSION} has {VALID_FROM} $f-vf; $other has {VALID_FROM} $other-vf;\n"
            f"  not {{ $other has {VALID_TO} $other-vto; $other-vto <= $f-vf; }};\n"
            f"  not {{ {VERSION} has {VALID_TO} $f-vto; $f-vto <= $other-vf; }};\n"
            f"select {VERSION}, $other;")


# --------------------------------------------------------------------------- checking invariants

def overlapping_current_versions_query() -> str:
    """Rows of ``$f`` and ``$other``, current versions of one timeline that overlap, with ``$f``'s type.
    Each pair comes back twice, once each way round."""
    return (f"match\n  let {VERSION}, $other in overlapping-current-facts();\n  {VERSION} isa! $type;\n"
            f"select {VERSION}, $other, $type;")


def empty_interval_query(start_label: str, end_label: str) -> str:
    """Rows of ``$f`` and its ``$type``, for each version whose ``end_label`` is not after its ``start_label``."""
    return (f"match\n  {VERSION} isa! $type; $type sub {BASE_FACT_LABEL};\n"
            f"  {VERSION} has {start_label} $start, has {end_label} $end; $end <= $start;\n"
            f"select {VERSION}, $type;")


# --------------------------------------------------------------------------- writing timelines

class _EntityVariables:
    """One match variable per distinct entity reference, in order of first use."""

    def __init__(self) -> None:
        self.by_ref: dict[Ref[Any], str] = {}

    def variable_for(self, ref: Ref[Any]) -> str:
        if ref not in self.by_ref:
            self.by_ref[ref] = f"$e{len(self.by_ref)}"
        return self.by_ref[ref]


def _new_version_statement(variable: str, timeline: TimelineKey[Any], version: NewVersion,
                           entities: _EntityVariables, system_from: datetime) -> str:
    values = {**version.content, **timeline.identity}
    links, ownerships = [], []
    for name, field in timeline.fact_type.fields().items():
        for value in _values_of(values.get(name), field.cardinality):
            if field.is_role:
                links.append(f"{field.label}: {entities.variable_for(value)}")
            else:
                ownerships.append(f"has {field.label} {literal(value, field.value_type)}")
    ownerships.append(f"has {VALID_FROM} {literal(version.valid.start)}")
    if version.valid.end is not None:
        ownerships.append(f"has {VALID_TO} {literal(version.valid.end)}")
    ownerships.append(f"has {SYSTEM_FROM} {literal(system_from)}")
    head = f"{variable} isa {timeline.fact_type.typeql_label}, links ({', '.join(links)})"
    return head + ",\n    " + ",\n    ".join(ownerships) + ";"


def timeline_lock_key(timeline: TimelineKey[Any]) -> str:
    """The timeline's identity as one string, such as ``employment employee=person:"P-1"``: the fact type,
    then each identity field's label and value, in label order. A role's value is the entity's key, under
    the type that declares the key, so the key is the same whichever type a ``Ref`` to the entity names."""
    parts = []
    for name, field in timeline.fact_type.identity_fields().items():
        value = timeline.identity[name]
        if field.is_role:
            key = value.type.key_field()
            parts.append((field.label, f"{key.declared_by.typeql_label}:{literal(value.key, key.value_type)}"))
        else:
            parts.append((field.label, literal(value, field.value_type)))
    return " ".join([timeline.fact_type.typeql_label, *(f"{label}={value}" for label, value in sorted(parts))])


def lock_timeline_query(timeline: TimelineKey[Any], system_time: datetime) -> str:
    """Create the timeline's lock, or set its last write to ``system_time``. Every write to the timeline
    changes its lock, so TypeDB rejects the second of two concurrent writes to it, even when the writes
    change no version in common."""
    key = literal(timeline_lock_key(timeline))
    return (f"put $lock isa {TIMELINE_LOCK_LABEL}, has {TIMELINE_KEY_LABEL} {key};\n"
            f"update $lock has {LAST_WRITE_LABEL} {literal(system_time)};")


def splice_query(timeline: TimelineKey[Any], close_iids: Sequence[str], new_versions: Sequence[NewVersion],
                 system_time: datetime) -> tuple[str, list[Ref[Any]]]:
    """One pipeline: match the players and superseded versions, close them, insert the new versions.

    Returns the query and the entity references it matches, so a caller that gets no rows back can
    tell which entity is missing.
    """
    entities = _EntityVariables()
    inserts = [_new_version_statement(f"$n{i}", timeline, version, entities, system_time)
               for i, version in enumerate(new_versions)]
    matches = [entity_pattern(variable, ref) for ref, variable in entities.by_ref.items()]
    matches += [f"$c{i} isa {timeline.fact_type.typeql_label}, iid {iid};" for i, iid in enumerate(close_iids)]
    stages = ["match\n  " + "\n  ".join(matches)] if matches else []
    if close_iids:
        stages.append("update\n  " + "\n  ".join(
            f"$c{i} has {SYSTEM_TO} {literal(system_time)};" for i in range(len(close_iids))))
    if inserts:
        stages.append("insert\n  " + "\n  ".join(inserts))
    return "\n".join(stages), list(entities.by_ref)
