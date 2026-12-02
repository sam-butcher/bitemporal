"""Generating the TypeQL schema for a model, and applying it to a database."""

from __future__ import annotations

from importlib.resources import files

from .fields import VALUE_TYPES, FieldKind
from .model import Model
from .records import Entity, Fact

FUNCTIONS = ("holds-as-of", "holds-at", "overlapping-current-facts")


def _tql(name: str) -> str:
    return files("bitemporal").joinpath("tql", f"{name}.tql").read_text()


def base_schema() -> str:
    return _tql("base")


def function_definitions() -> dict[str, str]:
    """Each generic function as its own ``define`` query, keyed by function name."""
    return {name: _tql(name) for name in FUNCTIONS}


def _plays(model: Model) -> dict[type[Entity], list[str]]:
    """Which entity types declare ``plays`` for which fact roles.

    ``Role[A | B]`` gives each of A and B its own ``plays``. ``Role[A]`` where A has subtypes gives only
    A a ``plays``; its subtypes inherit it. A listed type whose supertype is also listed is skipped,
    because it inherits the role anyway.
    """
    plays: dict[type[Entity], list[str]] = {e: [] for e in model.entities.values()}
    for fact in model.facts.values():
        for f in fact.fields().values():
            for player in f.players:
                if any(other is not player and issubclass(player, other) for other in f.players):
                    continue
                plays[player].append(f"{fact.__label__}:{f.label}")
    return plays


def _entity_definition(entity: type[Entity], plays: list[str]) -> str:
    head = f"entity {entity.__label__}"
    supertype = entity.supertype()
    if supertype is not None:
        head += f" sub {supertype.__label__}"
    if entity.__abstract__:
        head += " @abstract"
    clauses = []
    for f in entity.fields().values():
        if f.declared_by is not entity:
            continue
        if f.kind is FieldKind.KEY:
            clauses.append(f"owns {f.label} @key")
        else:
            clauses.append(f"owns {f.label} {f.cardinality.typeql_annotation}")
    clauses += [f"plays {p}" for p in plays]
    return ",\n    ".join([head, *clauses]) + ";"


def _fact_definition(fact: type[Fact]) -> str:
    clauses = [f"relation {fact.__label__} sub bitemporal-fact"]
    for f in fact.fields().values():
        if f.kind is FieldKind.SUBJECT:
            clauses.append(f"relates {f.label} as subject {f.cardinality.typeql_annotation}")
        elif f.kind is FieldKind.ROLE:
            clauses.append(f"relates {f.label} {f.cardinality.typeql_annotation}")
        else:
            clauses.append(f"owns {f.label} {f.cardinality.typeql_annotation}")
    return ",\n    ".join(clauses) + ";"


def domain_schema(model: Model) -> str:
    """The ``define`` for the model's own attribute, entity and fact types."""
    attributes = "\n  ".join(
        f"attribute {label}, value {VALUE_TYPES[vt]};" for label, vt in sorted(model.attributes.items()))
    plays = _plays(model)
    blocks = [attributes] if attributes else []
    blocks += [_entity_definition(e, plays[e]) for _, e in sorted(model.entities.items())]
    blocks += [_fact_definition(f) for _, f in sorted(model.facts.items())]
    return "define\n  " + "\n\n  ".join(blocks) + "\n"


def full_schema(model: Model) -> str:
    """Everything the library defines, as one readable TypeQL document."""
    return "\n".join([base_schema(), domain_schema(model), *function_definitions().values()])
