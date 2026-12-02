"""Generating the TypeQL schema for a model, and applying it to a database."""

from __future__ import annotations

from importlib.resources import files

from .fields import VALUE_TYPES, FieldKind
from .model import Model
from .records import Entity, Fact

FUNCTION_NAMES = ("holds-as-of", "holds-at", "overlapping-current-facts")


def _tql(name: str) -> str:
    return files("bitemporal").joinpath("typeql", f"{name}.tql").read_text()


def base_schema() -> str:
    return _tql("base")


def define_function(name: str) -> str:
    return "define\n" + _tql(name)


def redefine_function(name: str) -> str:
    return "redefine\n" + _tql(name)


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
    clauses = [f"relation {fact.typeql_label} sub bitemporal-fact"]
    for field in fact.fields().values():
        if field.kind is FieldKind.SUBJECT:
            clauses.append(f"relates {field.label} as subject {field.cardinality.typeql_annotation}")
        elif field.kind is FieldKind.ROLE:
            clauses.append(f"relates {field.label} {field.cardinality.typeql_annotation}")
        else:
            clauses.append(f"owns {field.label} {field.cardinality.typeql_annotation}")
    return ",\n    ".join(clauses) + ";"


def domain_schema(model: Model) -> str:
    """The ``define`` for the model's own attribute, entity and fact types."""
    attributes = "\n  ".join(f"attribute {label}, value {VALUE_TYPES[value_type]};"
                              for label, value_type in sorted(model.attributes.items()))
    plays = _plays(model)
    blocks = [attributes] if attributes else []
    blocks += [_entity_definition(entity, plays[entity]) for _, entity in sorted(model.entities.items())]
    blocks += [_fact_definition(field) for _, field in sorted(model.facts.items())]
    return "define\n  " + "\n\n  ".join(blocks) + "\n"


def full_schema(model: Model) -> str:
    """Everything the library defines, as one readable TypeQL document."""
    return "\n".join([base_schema(), domain_schema(model), *(define_function(name) for name in FUNCTION_NAMES)])
