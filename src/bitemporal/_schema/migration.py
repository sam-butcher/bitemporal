"""Planning a schema migration: the changes that make a database define what the library generates.

:func:`plan_migration` compares the database's definitions with the wanted ones, type by type and
clause by clause, and the library's functions by their text. A type or function that only the database
defines is never touched, so other applications can share the database. Each change is additive, meaning
it can't invalidate existing data (a new type, ``owns``, ``relates`` or ``plays``, a looser ``@card``, a
function), or destructive, meaning it might (a removal, a tighter or different annotation, a new supertype
or value type). TypeDB still refuses a destructive change that existing data violates.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass
from enum import Enum

from .._errors import DestructiveChangeError, SchemaMismatchError
from .definitions import ABSTRACT_ANNOTATION, Definition, SchemaDefinitions

_CAPABILITIES = ("owns", "relates", "plays")
_CARD = re.compile(r"@card\((\d+)\.\.(\d*)\)")


class Stage(Enum):
    """The order a migration's changes are made in, in one schema transaction. An annotation is removed
    before one of another kind replaces it; all the defines are one query, so new types can refer to each
    other; TypeDB takes one redefine per query; and removals come last."""
    REMOVE_ANNOTATION = 1
    DEFINE = 2
    REDEFINE = 3
    REMOVE = 4

    @property
    def verb(self) -> str:
        return {Stage.DEFINE: "define", Stage.REDEFINE: "redefine"}.get(self, "undefine")


@dataclass(frozen=True)
class SchemaChange:
    """One change to the schema, and whether it can invalidate existing data."""
    stage: Stage
    statement: str
    is_destructive: bool = False

    def __str__(self) -> str:
        return f"{self.stage.verb} {self.statement};"


@dataclass(frozen=True)
class MigrationPlan:
    """The changes a migration makes, in the order it makes them."""
    changes: tuple[SchemaChange, ...]

    def check_allowed(self, allow_destructive: bool) -> None:
        """Raise :class:`DestructiveChangeError`, listing them, if there are destructive changes and they
        aren't allowed."""
        destructive = [str(change) for change in self.changes if change.is_destructive]
        if destructive and not allow_destructive:
            raise DestructiveChangeError("these changes could invalidate existing data; pass "
                                         "allow_destructive=True to make them:\n  " + "\n  ".join(destructive))

    def queries(self) -> list[str]:
        """The queries that make the changes, to run in one schema transaction."""
        queries = []
        for stage in Stage:
            changes = [change for change in self.changes if change.stage is stage]
            if stage is Stage.DEFINE and changes:
                queries.append("define\n  " + ";\n  ".join(change.statement for change in changes) + ";")
            else:
                queries += map(str, changes)
        return queries


def plan_migration(live: SchemaDefinitions, wanted: SchemaDefinitions, functions: Collection[str]) -> MigrationPlan:
    """The changes that make ``live`` define each type in ``wanted`` as ``wanted`` does, and each function
    named in ``functions`` as ``wanted`` does, or not at all if ``wanted`` lacks it."""
    changes: list[SchemaChange] = []
    for label, definition in wanted.types.items():
        current = live.types.get(label)
        if current is None:
            changes.append(SchemaChange(Stage.DEFINE, definition.typeql()))
        else:
            changes += _changes_to_type(current, definition, wanted.types.keys())
    for name in functions:
        changes += _function_changes(name, live.functions.get(name), wanted.functions.get(name))
    return MigrationPlan(tuple(sorted(changes, key=lambda change: change.stage.value)))


def _function_changes(name: str, live: str | None, wanted: str | None) -> list[SchemaChange]:
    if live == wanted:
        return []
    if wanted is None:
        return [SchemaChange(Stage.REMOVE, f"fun {name}")]
    return [SchemaChange(Stage.DEFINE if live is None else Stage.REDEFINE, wanted)]


def _changes_to_type(live: Definition, wanted: Definition, wanted_labels: Collection[str]) -> list[SchemaChange]:
    if live.kind != wanted.kind:
        raise _by_hand(f"'{wanted.label}' is {live.kind} type in the database, but {wanted.kind} type in the model")
    return [*_abstract_changes(live, wanted),
            *_supertype_changes(live, wanted),
            *_value_type_changes(live, wanted),
            *_capability_changes(live, wanted, wanted_labels)]


def _abstract_changes(live: Definition, wanted: Definition) -> list[SchemaChange]:
    was_abstract, is_abstract = ABSTRACT_ANNOTATION in live.annotations, ABSTRACT_ANNOTATION in wanted.annotations
    if is_abstract and not was_abstract:
        return [SchemaChange(Stage.DEFINE, f"{wanted.kind} {wanted.label} {ABSTRACT_ANNOTATION}", is_destructive=True)]
    if was_abstract and not is_abstract:
        return [SchemaChange(Stage.REMOVE_ANNOTATION, f"{ABSTRACT_ANNOTATION} from {wanted.label}")]
    return []


def _supertype_changes(live: Definition, wanted: Definition) -> list[SchemaChange]:
    before, after = _clause(live, "sub"), _clause(wanted, "sub")
    if before == after:
        return []
    if after is None:
        assert before is not None
        return [SchemaChange(Stage.REMOVE, f"{' '.join(before)} from {wanted.label}", is_destructive=True)]
    stage = Stage.DEFINE if before is None else Stage.REDEFINE
    return [SchemaChange(stage, f"{wanted.kind} {wanted.label}, {' '.join(after)}", is_destructive=True)]


def _value_type_changes(live: Definition, wanted: Definition) -> list[SchemaChange]:
    """Changes to an attribute's value type. TypeDB lets only an abstract attribute have none, and the library
    never makes one abstract, so the value type is only ever replaced."""
    before, after = _clause(live, "value"), _clause(wanted, "value")
    if before == after:
        return []
    if before is None or after is None:
        raise _by_hand(f"'{wanted.label}' is '{live.typeql()}' in the database but '{wanted.typeql()}' in the model")
    return [SchemaChange(Stage.REDEFINE, f"{wanted.kind} {wanted.label}, {' '.join(after)}", is_destructive=True)]


def _clause(definition: Definition, keyword: str) -> tuple[str, ...] | None:
    return next((clause for clause in definition.clauses if clause[0] == keyword), None)


def _capability_changes(live: Definition, wanted: Definition, wanted_labels: Collection[str]) -> list[SchemaChange]:
    """Changes to the type's ``owns``, ``relates`` and ``plays``. A ``plays`` of a relation that ``wanted``
    doesn't define belongs to that relation, so it's left alone: an entity type can play roles in facts
    that another model, sharing the database, declares."""
    before, after = _capabilities(live), _capabilities(wanted)
    changes = []
    for capability, rest in after.items():
        if capability not in before:
            changes.append(SchemaChange(Stage.DEFINE, f"{wanted.kind} {wanted.label}, {' '.join(capability + rest)}"))
        elif before[capability] != rest:
            changes += _annotation_changes(wanted, capability, before[capability], rest)
    for capability in before.keys() - after.keys():
        if capability[0] == "plays" and capability[1].split(":")[0] not in wanted_labels:
            continue
        changes.append(SchemaChange(Stage.REMOVE, f"{' '.join(capability)} from {wanted.label}", is_destructive=True))
    return changes


def _capabilities(definition: Definition) -> dict[tuple[str, ...], tuple[str, ...]]:
    """Each ``owns``, ``relates`` and ``plays`` clause, keyed by its first two words (``owns note``)."""
    return {clause[:2]: clause[2:] for clause in definition.clauses if clause[0] in _CAPABILITIES}


def _annotation_changes(wanted: Definition, capability: tuple[str, ...], before: tuple[str, ...],
                        after: tuple[str, ...]) -> list[SchemaChange]:
    """Changes from one annotation of a capability to another: ``owns note @card(1..1)`` to ``@card(0..1)``.
    The library gives every capability exactly one annotation."""
    where = f"{wanted.label}: '{' '.join(capability)}'"
    old, new = before[-1:], after[-1:]
    if before[:-1] != after[:-1] or not _is_annotation(old) or not _is_annotation(new):
        raise _by_hand(f"{where} is '{' '.join(before)}' in the database but '{' '.join(after)}' in the model")
    clause = f"{wanted.kind} {wanted.label}, {' '.join(capability + after)}"
    if _category(old[0]) == _category(new[0]):
        return [SchemaChange(Stage.REDEFINE, clause, is_destructive=not _loosens(old[0], new[0]))]
    removal = f"{_category(old[0])} from {wanted.label} {' '.join(capability)}"
    return [SchemaChange(Stage.REMOVE_ANNOTATION, removal, is_destructive=True),
            SchemaChange(Stage.DEFINE, clause, is_destructive=True)]


def _is_annotation(words: tuple[str, ...]) -> bool:
    return len(words) == 1 and words[0].startswith("@")


def _category(annotation: str) -> str:
    """``@card(1..1)`` -> ``@card``."""
    return annotation.split("(")[0]


def _loosens(old: str, new: str) -> bool:
    """Whether ``@card`` ``new`` allows every count that ``old`` allows."""
    old_match, new_match = _CARD.fullmatch(old), _CARD.fullmatch(new)
    if old_match is None or new_match is None:
        return False
    old_min, old_max = int(old_match[1]), old_match[2]
    new_min, new_max = int(new_match[1]), new_match[2]
    return new_min <= old_min and (new_max == "" or (old_max != "" and int(new_max) >= int(old_max)))


def _by_hand(problem: str) -> SchemaMismatchError:
    return SchemaMismatchError(f"{problem}; the library doesn't make this change, so make it by hand")
