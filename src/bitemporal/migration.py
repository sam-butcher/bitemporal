"""Planning a schema migration: the changes that make a database define the types the library generates.

:func:`plan_migration` compares the database's definitions with the generated ones, type by type and
clause by clause. A type that only the database defines is never touched, so other applications' types
can share the database. Each change is additive, meaning it can't invalidate existing data (a new type,
``owns``, ``relates`` or ``plays``, or a looser ``@card``), or destructive, meaning it might (a removal, a
tighter or different annotation, a new supertype or value type). TypeDB still refuses a destructive
change that existing data violates.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from .definitions import Definition
from .errors import SchemaMismatchError

_CAPABILITIES = ("owns", "relates", "plays")
_ABSTRACT = "@abstract"
_CARD = re.compile(r"@card\((\d+)\.\.(\d*)\)")


@dataclass(frozen=True)
class SchemaChange:
    """One change to the schema, as a TypeQL query, and whether it can invalidate existing data."""
    verb: Literal["define", "redefine", "undefine"]
    statement: str
    is_destructive: bool

    def __str__(self) -> str:
        return f"{self.verb} {self.statement};"


def plan_migration(live: Mapping[str, Definition], wanted: Mapping[str, Definition]) -> list[SchemaChange]:
    """The changes that make ``live`` define each type in ``wanted`` as ``wanted`` does."""
    changes: list[SchemaChange] = []
    for label, definition in wanted.items():
        current = live.get(label)
        if current is None:
            changes.append(SchemaChange("define", definition.typeql(), is_destructive=False))
        else:
            changes += _changes_to_type(current, definition)
    return changes


def migration_queries(changes: Sequence[SchemaChange]) -> list[str]:
    """The queries that make ``changes``, in an order that works. Annotations are removed first, so that
    one can be replaced by another kind. Every define goes in one query, so new types can refer to each
    other. Each redefine is its own query, as TypeDB takes one per query. The other removals come last."""
    removed_annotations = [str(change) for change in changes
                           if change.verb == "undefine" and change.statement.startswith("@")]
    defines = [change.statement for change in changes if change.verb == "define"]
    redefines = [str(change) for change in changes if change.verb == "redefine"]
    removals = [str(change) for change in changes
                if change.verb == "undefine" and not change.statement.startswith("@")]
    define = ["define\n  " + ";\n  ".join(defines) + ";"] if defines else []
    return [*removed_annotations, *define, *redefines, *removals]


def _changes_to_type(live: Definition, wanted: Definition) -> list[SchemaChange]:
    if live.kind != wanted.kind:
        raise SchemaMismatchError(f"'{wanted.label}' is {live.kind} type in the database, but the model makes it "
                                  f"{wanted.kind} type; change it by hand")
    return [*_abstract_changes(live, wanted),
            *_single_clause_changes(live, wanted, "sub"),
            *_single_clause_changes(live, wanted, "value"),
            *_capability_changes(live, wanted)]


def _abstract_changes(live: Definition, wanted: Definition) -> list[SchemaChange]:
    was_abstract, is_abstract = _ABSTRACT in live.annotations, _ABSTRACT in wanted.annotations
    if is_abstract and not was_abstract:
        return [SchemaChange("define", f"{wanted.kind} {wanted.label} {_ABSTRACT}", is_destructive=True)]
    if was_abstract and not is_abstract:
        return [SchemaChange("undefine", f"{_ABSTRACT} from {wanted.label}", is_destructive=False)]
    return []


def _single_clause_changes(live: Definition, wanted: Definition, keyword: str) -> list[SchemaChange]:
    """Changes to a type's supertype (``sub``) or an attribute's value type (``value``)."""
    before, after = _clause(live, keyword), _clause(wanted, keyword)
    if before == after:
        return []
    if after is None:
        assert before is not None
        return [SchemaChange("undefine", f"{' '.join(before)} from {wanted.label}", is_destructive=True)]
    verb: Literal["define", "redefine"] = "define" if before is None else "redefine"
    return [SchemaChange(verb, f"{wanted.kind} {wanted.label}, {' '.join(after)}", is_destructive=True)]


def _clause(definition: Definition, keyword: str) -> tuple[str, ...] | None:
    return next((clause for clause in definition.clauses if clause[0] == keyword), None)


def _capability_changes(live: Definition, wanted: Definition) -> list[SchemaChange]:
    """Changes to the type's ``owns``, ``relates`` and ``plays``."""
    before, after = _capabilities(live), _capabilities(wanted)
    changes = []
    for capability, rest in after.items():
        if capability not in before:
            changes.append(SchemaChange("define", f"{wanted.kind} {wanted.label}, {' '.join(capability + rest)}",
                                        is_destructive=False))
        elif before[capability] != rest:
            changes += _annotation_changes(wanted, capability, before[capability], rest)
    for capability in before.keys() - after.keys():
        changes.append(SchemaChange("undefine", f"{' '.join(capability)} from {wanted.label}", is_destructive=True))
    return changes


def _capabilities(definition: Definition) -> dict[tuple[str, ...], tuple[str, ...]]:
    """Each ``owns``, ``relates`` and ``plays`` clause, keyed by its first two words (``owns note``)."""
    return {clause[:2]: clause[2:] for clause in definition.clauses if clause[0] in _CAPABILITIES}


def _annotation_changes(wanted: Definition, capability: tuple[str, ...], before: tuple[str, ...],
                        after: tuple[str, ...]) -> list[SchemaChange]:
    """Changes from one annotation of a capability to another: ``owns note @card(1..1)`` to ``@card(0..1)``."""
    where = f"{wanted.label}: '{' '.join(capability)}'"
    if _words(before) != _words(after):
        raise SchemaMismatchError(f"{where} is '{' '.join(before)}' in the database but '{' '.join(after)}' in "
                                  f"the model; change it by hand")
    old, new = _annotation(before, where), _annotation(after, where)
    clause = f"{wanted.kind} {wanted.label}, {' '.join(capability + after)}"
    if old is not None and _category(old) == _category(new):
        return [SchemaChange("redefine", clause, is_destructive=not _loosens(old, new))]
    removal = [] if old is None else [
        SchemaChange("undefine", f"{_category(old)} from {wanted.label} {' '.join(capability)}", is_destructive=True)]
    return [*removal, SchemaChange("define", clause, is_destructive=True)]


def _words(rest: tuple[str, ...]) -> tuple[str, ...]:
    """A clause's words that aren't annotations, such as ``as subject``."""
    return tuple(word for word in rest if not word.startswith("@"))


def _annotation(rest: tuple[str, ...], where: str) -> str | None:
    annotations = [word for word in rest if word.startswith("@")]
    if len(annotations) > 1:
        raise SchemaMismatchError(f"{where} has several annotations, which the library never defines")
    return annotations[0] if annotations else None


def _category(annotation: str | None) -> str | None:
    """``@card(1..1)`` -> ``@card``."""
    return None if annotation is None else annotation.split("(")[0]


def _loosens(old: str, new: str | None) -> bool:
    """Whether ``@card`` ``new`` allows every count that ``old`` allows."""
    old_match, new_match = _CARD.fullmatch(old), _CARD.fullmatch(new or "")
    if old_match is None or new_match is None:
        return False
    old_min, old_max = int(old_match[1]), old_match[2]
    new_min, new_max = int(new_match[1]), new_match[2]
    return new_min <= old_min and (new_max == "" or (old_max != "" and int(new_max) >= int(old_max)))
