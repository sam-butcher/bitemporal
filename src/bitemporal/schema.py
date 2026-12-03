"""Generating the TypeQL schema for a model, and applying it to a database."""

from __future__ import annotations

from importlib.resources import files

from .fields import FACT_ID_LABEL, VALUE_TYPES, FieldKind
from .model import Model
from .records import Entity, Fact

FUNCTION_NAMES = ("holds-as-of", "holds-at", "overlapping-current-facts")


def _tql(name: str) -> str:
    return files("bitemporal").joinpath("typeql", f"{name}.tql").read_text()


def base_schema() -> str:
    return _tql("base")


SAME_TIMELINE = {
    FieldKind.SUBJECT: ("{ $a links (subject: $s); $b links (subject: $s); "
                        "not { $a links (subject: $x); not { $b links (subject: $x); }; }; }"),
    FieldKind.FACT_ID: "{ $a has fact-id $id; $b has fact-id $id; }",
}
"""When two versions of a fact type belong to one timeline, for each way a fact can be identified."""


def define_function(name: str, model: Model) -> str:
    return "define\n" + _function(name, model)


def redefine_function(name: str, model: Model) -> str:
    return "redefine\n" + _function(name, model)


def _function(name: str, model: Model) -> str:
    """A function's definition. In ``overlapping-current-facts``, ``SAME_TIMELINE`` becomes the condition
    that two versions belong to one timeline: they have the same subjects, or the same FactId. Only the
    ways the model's facts are identified are included: TypeDB rejects a branch that no type can match."""
    text = _tql(name)
    if "SAME_TIMELINE" not in text:
        return text
    used = {_identified_by(fact) for fact in model.facts.values()} or {FieldKind.SUBJECT}
    branches = [condition for kind, condition in SAME_TIMELINE.items() if kind in used]
    return text.replace("SAME_TIMELINE", " or ".join(branches))


def _identified_by(fact_type: type[Fact]) -> FieldKind:
    """``FACT_ID`` for a fact identified by a FactId, ``SUBJECT`` for one identified by its subjects."""
    kinds = {field.kind for field in fact_type.identity_fields().values()}
    return FieldKind.FACT_ID if FieldKind.FACT_ID in kinds else FieldKind.SUBJECT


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


def _attribute_definition(label: str, value_type: type, is_fact_id: bool) -> str:
    supertype = f" sub {FACT_ID_LABEL}" if is_fact_id else ""
    return f"attribute {label}{supertype}, value {VALUE_TYPES[value_type]};"


def domain_schema(model: Model) -> str:
    """The ``define`` for the model's own attribute, entity and fact types."""
    attributes = "\n  ".join(_attribute_definition(label, value_type, label in model.fact_id_labels)
                              for label, value_type in sorted(model.attributes.items()))
    plays = _plays(model)
    blocks = [attributes] if attributes else []
    blocks += [_entity_definition(entity, plays[entity]) for _, entity in sorted(model.entities.items())]
    blocks += [_fact_definition(field) for _, field in sorted(model.facts.items())]
    return "define\n  " + "\n\n  ".join(blocks) + "\n"


def full_schema(model: Model) -> str:
    """Everything the library defines, as one readable TypeQL document."""
    return "\n".join([base_schema(), domain_schema(model), *(define_function(name, model) for name in FUNCTION_NAMES)])
