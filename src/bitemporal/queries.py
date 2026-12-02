"""Every TypeQL query the library sends, built from Python values, references and write plans.

No other module writes TypeQL: the static schema and functions are in ``tql/``, and everything
else is built here.
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from .fields import Cardinality
from .records import Entity, Ref, TimelineKey
from .splice import NewVersion

# --------------------------------------------------------------------------- values and entities


def literal(value: Any, value_type: type | None = None) -> str:
    """A TypeQL literal for ``value``. ``value_type`` picks the TypeQL type when Python's is ambiguous."""
    value_type = value_type or type(value)
    if value_type is bool:
        return "true" if value else "false"
    if value_type is str:
        return json.dumps(value, ensure_ascii=False)
    if value_type is int:
        return str(int(value))
    if value_type is float:
        value = float(value)
        if not math.isfinite(value):
            raise ValueError(f"TypeQL can't represent {value!r}")
        text = format(Decimal(repr(value)), "f")
        return text if "." in text else text + ".0"
    if value_type is Decimal:
        value = Decimal(value)
        if not value.is_finite():
            raise ValueError(f"TypeQL can't represent {value!r}")
        return format(value, "f") + "dec"
    if issubclass(value_type, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError(f"datetimes must be timezone-aware, got {value!r}")
        text = value.astimezone(timezone.utc).replace(tzinfo=None).isoformat()
        return text + "Z"
    if issubclass(value_type, date):
        return value.isoformat()
    raise TypeError(f"no TypeQL literal for {value!r}")


def entity_pattern(variable: str, ref: Ref[Any]) -> str:
    key = ref.type.key_field()
    return f"{variable} isa {ref.type.__label__}, has {key.label} {literal(ref.key, key.value_type)};"


def insert_entity_query(entity: Entity) -> str:
    ownerships = [f"has {field.label} {literal(value, field.value_type)}"
                  for field in type(entity).fields().values()
                  for value in _values_of(getattr(entity, field.python_name), field.cardinality)]
    return f"insert $e isa {type(entity).__label__}" + "".join(f", {ownership}" for ownership in ownerships) + ";"


def entity_exists_query(ref: Ref[Any]) -> str:
    return f"match {entity_pattern('$e', ref)}"


def load_entity_query(ref: Ref[Any]) -> str:
    """Rows of ``$t`` (the entity's concrete type) and ``$a`` (each attribute it owns)."""
    return f"match\n  {entity_pattern('$e', ref)}\n  $e isa! $t, has $a;\nselect $t, $a;"


def _values_of(value: Any, cardinality: Cardinality) -> Sequence[Any]:
    if cardinality is Cardinality.MANY:
        return value
    return [] if value is None else [value]


# --------------------------------------------------------------------------- reading timelines

def timeline_pattern(timeline: TimelineKey, variable: str = "$v") -> str:
    """Binds ``variable`` to every version (current or not) of the timeline."""
    fields = timeline.fact_type.subject_fields()
    links = ", ".join(f"{fields[name].label}: $s{i}" for i, name in enumerate(fields))
    lines = [f"{variable} isa! {timeline.fact_type.__label__}, links ({links});"]
    lines += [entity_pattern(f"$s{i}", timeline.subjects[name]) for i, name in enumerate(fields)]
    return "\n  ".join(lines)


def current_pattern(variable: str = "$v") -> str:
    """The version is still believed: it has no system end."""
    return f"not {{ {variable} has system-to $cur-st; }};"


def believed_at_pattern(known_at: datetime, variable: str = "$v") -> str:
    """The version was believed at system time ``known_at``."""
    known = literal(known_at)
    return (f"{variable} has system-from $bel-sf; $bel-sf <= {known}; "
            f"not {{ {variable} has system-to $bel-st; $bel-st <= {known}; }};")


def holds_at_pattern(valid_at: datetime, variable: str = "$v") -> str:
    """The version holds at ``valid_at`` under current belief."""
    return f"true == holds-at({variable}, {literal(valid_at)});"


def holds_as_of_pattern(valid_at: datetime, known_at: datetime, variable: str = "$v") -> str:
    """The version held at ``valid_at``, as believed at ``known_at``."""
    return f"true == holds-as-of({variable}, {literal(valid_at)}, {literal(known_at)});"


def read_versions_query(timeline: TimelineKey, player_key_labels: Sequence[str], filter_pattern: str = "") -> str:
    """Everything a read needs about each version ``$v``: its attributes ``$a`` (timestamps included),
    and for each role player its role ``$r``, concrete type ``$pt`` and key ``$k``.

    The two parts are independent ``try`` blocks, so a version comes back as one row per pairing of an
    attribute with a role player, for the caller to de-duplicate. Only the players' key attributes are
    fetched: ``player_key_labels`` lists the keys of every entity type that can play one of the roles.
    """
    if len(player_key_labels) == 1:
        key_types = f"$k isa {player_key_labels[0]};"
    else:
        key_types = " or ".join(f"{{ $k isa {label}; }}" for label in player_key_labels) + ";"
    return (f"match\n  {_filtered_versions_pattern(timeline, filter_pattern)}\n  try {{ $v has $a; }};\n"
            f"  try {{ $v links ($r: $p); $p isa! $pt, has $k; {key_types} }};\nselect $v, $a, $r, $pt, $k;")


def latest_system_time_query(timeline: TimelineKey) -> str:
    """One row with ``$m``, the latest ``system-from`` or ``system-to`` on any version of the timeline."""
    return (f"match\n  {timeline_pattern(timeline)}\n"
            f"  {{ $v has system-from $t; }} or {{ $v has system-to $t; }};\nreduce $m = max($t);")


def overlapping_versions_query(timeline: TimelineKey) -> str:
    """Rows for each current version of the timeline that overlaps another, via ``overlapping-current-facts``."""
    return (f"match\n  let $v, $other in overlapping-current-facts();\n  {timeline_pattern(timeline)}\n"
            f"select $v, $other;")


def _filtered_versions_pattern(timeline: TimelineKey, filter_pattern: str) -> str:
    return timeline_pattern(timeline) + (f"\n  {filter_pattern}" if filter_pattern else "")


# --------------------------------------------------------------------------- writing timelines

class _EntityVariables:
    """One match variable per distinct entity reference, in order of first use."""

    def __init__(self) -> None:
        self.by_ref: dict[Ref[Any], str] = {}

    def variable_for(self, ref: Ref[Any]) -> str:
        if ref not in self.by_ref:
            self.by_ref[ref] = f"$e{len(self.by_ref)}"
        return self.by_ref[ref]


def _new_version_statement(variable: str, timeline: TimelineKey, version: NewVersion,
                           entities: _EntityVariables, system_from: datetime) -> str:
    values = {**version.content, **timeline.subjects}
    links, ownerships = [], []
    for name, field in timeline.fact_type.fields().items():
        for value in _values_of(values.get(name), field.cardinality):
            if field.is_role:
                links.append(f"{field.label}: {entities.variable_for(value)}")
            else:
                ownerships.append(f"has {field.label} {literal(value, field.value_type)}")
    ownerships.append(f"has valid-from {literal(version.valid.start)}")
    if version.valid.end is not None:
        ownerships.append(f"has valid-to {literal(version.valid.end)}")
    ownerships.append(f"has system-from {literal(system_from)}")
    head = f"{variable} isa {timeline.fact_type.__label__}, links ({', '.join(links)})"
    return head + ",\n    " + ",\n    ".join(ownerships) + ";"


def splice_query(timeline: TimelineKey, close_iids: Sequence[str], new_versions: Sequence[NewVersion],
                 system_time: datetime) -> tuple[str, list[Ref[Any]]]:
    """One pipeline: match the players and superseded versions, close them, insert the new versions.

    Returns the query and the entity references it matches, so a caller that gets no rows back can
    tell which entity is missing.
    """
    entities = _EntityVariables()
    inserts = [_new_version_statement(f"$n{i}", timeline, version, entities, system_time)
               for i, version in enumerate(new_versions)]
    matches = [entity_pattern(variable, ref) for ref, variable in entities.by_ref.items()]
    matches += [f"$c{i} isa {timeline.fact_type.__label__}, iid {iid};" for i, iid in enumerate(close_iids)]
    stages = ["match\n  " + "\n  ".join(matches)] if matches else []
    if close_iids:
        stages.append("update\n  " + "\n  ".join(
            f"$c{i} has system-to {literal(system_time)};" for i in range(len(close_iids))))
    if inserts:
        stages.append("insert\n  " + "\n  ".join(inserts))
    return "\n".join(stages), list(entities.by_ref)
