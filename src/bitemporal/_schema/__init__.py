"""Generating the TypeQL schema for a model: the base types, the model's own types, and the functions."""

from __future__ import annotations

from collections.abc import Mapping
from importlib.resources import files

from .._fields import BASE_FACT_LABEL, FACT_ID_LABEL, SUBJECT_ROLE, VALUE_TYPES, FieldKind
from .._model import AttributeType, Model
from .._records import Entity, Fact
from .definitions import Definition, SchemaDefinitions, parse_schema

OVERLAP_FUNCTION = "overlapping-current-facts"
# Writes check one timeline for overlaps with their own query, _queries.overlapping_versions_query, which
# repeats this function's overlap condition: change both together.
FUNCTION_NAMES = ("holds-as-of", "holds-at", OVERLAP_FUNCTION)
"""The functions the library defines. Migration changes these, and no others."""

SAME_SUBJECTS = ("{ $a links (subject: $s); $b links (subject: $s); "
                 "not { $a links (subject: $x); not { $b links (subject: $x); }; }; }")
SAME_FACT_ID = "{ $a has fact-id $id; $b has fact-id $id; }"


def _tql(name: str) -> str:
    return files(__name__).joinpath("typeql", f"{name}.tql").read_text()


def base_schema() -> str:
    return _tql("base")


def full_schema(model: Model) -> str:
    """Everything the library defines for ``model`` in an empty database, as one readable TypeQL document."""
    types = base_schema() + domain_schema(model)
    return "\n".join([types, *_function_definitions(parse_schema(types).types)])


def wanted_schema(model: Model, live: Mapping[str, Definition]) -> SchemaDefinitions:
    """What a database whose types are ``live`` should define once migrated: the library's and the model's
    types, and the library's functions for every type it will then have, the model's or not."""
    types = parse_schema(base_schema() + domain_schema(model)).types
    functions = parse_schema("\n".join(_function_definitions({**live, **types}))).functions
    return SchemaDefinitions(types, functions)


def _function_definitions(types: Mapping[str, Definition]) -> list[str]:
    """A ``define`` for each of the library's functions that a schema with ``types`` can have."""
    branches = _same_timeline_conditions(types)
    texts = [_tql(name) for name in FUNCTION_NAMES if name != OVERLAP_FUNCTION]
    if branches:
        texts.append(_tql(OVERLAP_FUNCTION).replace("SAME_TIMELINE", " or ".join(branches)))
    return ["define\n" + text for text in texts]


def _same_timeline_conditions(types: Mapping[str, Definition]) -> list[str]:
    """When two versions are one timeline, for each way the schema's facts are identified: by subjects,
    by a FactId, or both. ``overlapping-current-facts`` matches any of them. TypeDB rejects a branch no type
    can match, and the function covers every fact type in the database, so the branches come from the
    database's types, not one model's. With neither, the function can't be defined at all."""
    clauses = [clause for definition in types.values() for clause in definition.clauses]
    fact_ids = {label for label, definition in types.items() if ("sub", FACT_ID_LABEL) in definition.clauses}
    has_subjects = any(clause[0] == "relates" and clause[2:4] == ("as", SUBJECT_ROLE) for clause in clauses)
    has_fact_ids = any(clause[0] == "owns" and clause[1] in fact_ids for clause in clauses)
    return [SAME_SUBJECTS] * has_subjects + [SAME_FACT_ID] * has_fact_ids


def _plays(model: Model) -> dict[type[Entity], list[str]]:
    """Which entity types declare ``plays`` for which fact roles.

    ``Role[A | B]`` gives each of A and B its own ``plays``. ``Role[A]`` where A has subtypes gives only
    A a ``plays``; its subtypes inherit it. A listed type whose supertype is also listed is skipped,
    because it inherits the role anyway.
    """
    plays: dict[type[Entity], list[str]] = {entity: [] for entity in model.entities.values()}
    for fact in model.facts.values():
        for field in fact.fields().values():
            for player in field.players:
                if any(other is not player and issubclass(player, other) for other in field.players):
                    continue
                plays[player].append(f"{fact.typeql_label}:{field.label}")
    return plays


def _entity_definition(entity: type[Entity], plays: list[str]) -> str:
    head = f"entity {entity.typeql_label}"
    supertype = entity.supertype()
    if supertype is not None:
        head += f" sub {supertype.typeql_label}"
    if entity.is_abstract:
        head += " @abstract"
    clauses = []
    for field in entity.fields().values():
        if field.declared_by is not entity:
            continue
        if field.kind is FieldKind.KEY:
            clauses.append(f"owns {field.label} @key")
        else:
            clauses.append(f"owns {field.label} {field.cardinality.typeql_annotation}")
    clauses += [f"plays {role}" for role in plays]
    return ",\n    ".join([head, *clauses]) + ";"


def _fact_definition(fact: type[Fact]) -> str:
    clauses = [f"relation {fact.typeql_label} sub {BASE_FACT_LABEL}"]
    for field in fact.fields().values():
        if field.kind is FieldKind.SUBJECT:
            clauses.append(f"relates {field.label} as subject {field.cardinality.typeql_annotation}")
        elif field.kind is FieldKind.ROLE:
            clauses.append(f"relates {field.label} {field.cardinality.typeql_annotation}")
        else:
            clauses.append(f"owns {field.label} {field.cardinality.typeql_annotation}")
    return ",\n    ".join(clauses) + ";"


def _attribute_definition(label: str, attribute: AttributeType) -> str:
    supertype = f" sub {FACT_ID_LABEL}" if attribute.is_fact_id else ""
    return f"attribute {label}{supertype}, value {VALUE_TYPES[attribute.value_type]};"


def domain_schema(model: Model) -> str:
    """The ``define`` for the model's own attribute, entity and fact types."""
    attributes = "\n  ".join(_attribute_definition(label, attribute)
                              for label, attribute in sorted(model.attributes.items()))
    plays = _plays(model)
    blocks = [attributes] if attributes else []
    blocks += [_entity_definition(entity, plays[entity]) for _, entity in sorted(model.entities.items())]
    blocks += [_fact_definition(fact) for _, fact in sorted(model.facts.items())]
    return "define\n  " + "\n\n  ".join(blocks) + "\n"
