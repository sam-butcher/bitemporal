"""Every TypeQL query the library sends, built from Python values, references and write plans.

No other module writes TypeQL: the static schema and functions are in ``tql/``, and everything
else is built here.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from .fields import Cardinality
from .records import Entity, Fact, Ref

# --------------------------------------------------------------------------- values and entities


def literal(value: Any, value_type: type | None = None) -> str:
    """A TypeQL literal for ``value``. ``value_type`` picks the TypeQL type when Python's is ambiguous."""
    vt = value_type or type(value)
    if vt is bool:
        return "true" if value else "false"
    if vt is str:
        return json.dumps(value, ensure_ascii=False)
    if vt is int:
        return str(int(value))
    if vt is float:
        value = float(value)
        if not math.isfinite(value):
            raise ValueError(f"TypeQL can't represent {value!r}")
        text = format(Decimal(repr(value)), "f")
        return text if "." in text else text + ".0"
    if vt is Decimal:
        value = Decimal(value)
        if not value.is_finite():
            raise ValueError(f"TypeQL can't represent {value!r}")
        return format(value, "f") + "dec"
    if issubclass(vt, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError(f"datetimes must be timezone-aware, got {value!r}")
        text = value.astimezone(timezone.utc).replace(tzinfo=None).isoformat()
        return text + "Z"
    if issubclass(vt, date):
        return value.isoformat()
    raise TypeError(f"no TypeQL literal for {value!r}")


def entity_match(var: str, ref: Ref[Any]) -> str:
    key = ref.type.key_field()
    return f"{var} isa {ref.type.__label__}, has {key.label} {literal(ref.key, key.value_type)};"


def entity_insert(entity: Entity) -> str:
    owns = [f"has {f.label} {literal(v, f.value_type)}"
            for f in type(entity).fields().values()
            for v in _items(getattr(entity, f.python_name), f.cardinality)]
    return f"insert $e isa {type(entity).__label__}" + "".join(f", {o}" for o in owns) + ";"


def entity_exists(ref: Ref[Any]) -> str:
    return f"match {entity_match('$e', ref)}"


def entity_load(ref: Ref[Any]) -> str:
    """Rows of ``$t`` (the entity's concrete type) and ``$a`` (each attribute it owns)."""
    return f"match\n  {entity_match('$e', ref)}\n  $e isa! $t, has $a;\nselect $t, $a;"


def _items(value: Any, cardinality: Cardinality) -> Sequence[Any]:
    if cardinality is Cardinality.MANY:
        return value
    return [] if value is None else [value]


# --------------------------------------------------------------------------- reading timelines

def timeline_match(fact_type: type[Fact], subjects: Mapping[str, Ref[Any]], var: str = "$v") -> str:
    """Pattern binding ``var`` to every version (current or not) of one timeline."""
    fields = fact_type.subject_fields()
    links = ", ".join(f"{fields[n].label}: $s{i}" for i, n in enumerate(fields))
    lines = [f"{var} isa! {fact_type.__label__}, links ({links});"]
    lines += [entity_match(f"$s{i}", subjects[n]) for i, n in enumerate(fields)]
    return "\n  ".join(lines)


def current(var: str = "$v") -> str:
    """Filter: the version is still believed (it has no system end)."""
    return f"not {{ {var} has system-to $cur-st; }};"


def believed_at(known_at: datetime, var: str = "$v") -> str:
    """Filter: the version was believed at system time ``known_at``."""
    tt = literal(known_at)
    return f"{var} has system-from $bel-sf; $bel-sf <= {tt}; not {{ {var} has system-to $bel-st; $bel-st <= {tt}; }};"


def holds_at(valid_at: datetime, var: str = "$v") -> str:
    """Filter: the version holds at ``valid_at`` under current belief."""
    return f"true == holds-at({var}, {literal(valid_at)});"


def holds_as_of(valid_at: datetime, known_at: datetime, var: str = "$v") -> str:
    """Filter: the version held at ``valid_at``, as believed at ``known_at``."""
    return f"true == holds-as-of({var}, {literal(valid_at)}, {literal(known_at)});"


def version_rows(fact_type: type[Fact], subjects: Mapping[str, Ref[Any]], key_labels: Sequence[str],
                 filters: str = "") -> str:
    """One query for everything a read needs about each version ``$v``: its attributes ``$a`` (timestamps
    included), and for each role player its role ``$r``, concrete type ``$pt`` and key ``$k``.

    The two parts are independent ``try`` blocks, so a version comes back as one row per pairing of
    an attribute with a role player; the caller de-duplicates. Only key attributes of players are
    fetched; ``key_labels`` lists the keys of every entity type that can play one of the fact's roles.
    """
    if len(key_labels) == 1:
        keys = f"$k isa {key_labels[0]};"
    else:
        keys = " or ".join(f"{{ $k isa {label}; }}" for label in key_labels) + ";"
    return (f"match\n  {_versions(fact_type, subjects, filters)}\n  try {{ $v has $a; }};\n"
            f"  try {{ $v links ($r: $p); $p isa! $pt, has $k; {keys} }};\nselect $v, $a, $r, $pt, $k;")


def latest_system_time(fact_type: type[Fact], subjects: Mapping[str, Ref[Any]]) -> str:
    """One row with ``$m``, the latest ``system-from`` or ``system-to`` on any version of the timeline."""
    return (f"match\n  {timeline_match(fact_type, subjects)}\n"
            f"  {{ $v has system-from $t; }} or {{ $v has system-to $t; }};\nreduce $m = max($t);")


def timeline_overlaps(fact_type: type[Fact], subjects: Mapping[str, Ref[Any]]) -> str:
    """Rows for each current version of the timeline that overlaps another, via ``overlapping-current-facts``."""
    return (f"match\n  let $v, $other in overlapping-current-facts();\n  {timeline_match(fact_type, subjects)}\n"
            f"select $v, $other;")


def _versions(fact_type: type[Fact], subjects: Mapping[str, Ref[Any]], filters: str) -> str:
    return timeline_match(fact_type, subjects) + (f"\n  {filters}" if filters else "")


# --------------------------------------------------------------------------- writing timelines

class _Vars:
    """Allocates one match variable per distinct entity reference."""

    def __init__(self) -> None:
        self.refs: dict[Ref[Any], str] = {}

    def of(self, ref: Ref[Any]) -> str:
        if ref not in self.refs:
            self.refs[ref] = f"$e{len(self.refs)}"
        return self.refs[ref]


def version_insert(var: str, fact_type: type[Fact], values: Mapping[str, Any], refs: _Vars,
                   valid_from: datetime, valid_to: datetime | None, system_from: datetime) -> str:
    links, owns = [], []
    for name, f in fact_type.fields().items():
        for item in _items(values.get(name), f.cardinality):
            if f.is_role:
                links.append(f"{f.label}: {refs.of(item)}")
            else:
                owns.append(f"has {f.label} {literal(item, f.value_type)}")
    owns.append(f"has valid-from {literal(valid_from)}")
    if valid_to is not None:
        owns.append(f"has valid-to {literal(valid_to)}")
    owns.append(f"has system-from {literal(system_from)}")
    return f"{var} isa {fact_type.__label__}, links ({', '.join(links)}),\n    " + ",\n    ".join(owns) + ";"


def splice_query(fact_type: type[Fact], subjects: Mapping[str, Ref[Any]], closes: Sequence[str],
                 inserts: Sequence[tuple[Mapping[str, Any], datetime, datetime | None]],
                 system_time: datetime) -> tuple[str, list[Ref[Any]]]:
    """One pipeline: match the players and superseded versions, close them, insert the new versions.

    Returns the query and the entity references it matches, so a caller that gets no rows back can
    tell which entity is missing.
    """
    refs = _Vars()
    inserted = [
        version_insert(f"$n{i}", fact_type, {**content, **subjects}, refs, vf, vt, system_time)
        for i, (content, vf, vt) in enumerate(inserts)
    ]
    match = [entity_match(var, ref) for ref, var in refs.refs.items()]
    match += [f"$c{i} isa {fact_type.__label__}, iid {iid};" for i, iid in enumerate(closes)]
    parts = ["match\n  " + "\n  ".join(match)] if match else []
    if closes:
        parts.append("update\n  " + "\n  ".join(
            f"$c{i} has system-to {literal(system_time)};" for i in range(len(closes))))
    if inserted:
        parts.append("insert\n  " + "\n  ".join(inserted))
    return "\n".join(parts), list(refs.refs)
