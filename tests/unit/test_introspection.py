from datetime import datetime

import pytest

from bitemporal import Entity, Fact, ModelError, SchemaMismatchError
from bitemporal._fields import Cardinality, FieldKind
from bitemporal._model import Model
from bitemporal._schema.definitions import Definition, parse_schema
from bitemporal._schema.introspection import types_from_schema

BASE = """define

attribute valid-from,
 value datetime-tz;
attribute person-id,
 value string;
attribute started_on,
 value datetime-tz;
relation bitemporal-fact @abstract,
  relates subject @card(1..),
  owns valid-from @card(1..1);
"""

PERSON = """entity person,
  owns person-id @key,
  plays contract:worker;
"""


def build(*definitions, label="contract", model=()):
    return {t.typeql_label: t for t in types_from_schema(BASE + "".join(definitions), label, Model(model))}


def test_parsing_canonical_define_text():
    definitions = parse_schema(BASE + PERSON).types
    assert definitions["person"] == Definition(
        "entity", "person", (), (("owns", "person-id", "@key"), ("plays", "contract:worker")))
    assert definitions["bitemporal-fact"].annotations == ("@abstract",)
    assert definitions["valid-from"].clauses == (("value", "datetime-tz"),)


def test_parsing_functions_and_string_literals():
    parsed = parse_schema("""define
  attribute code, value string @regex("a;b, c");
  fun same($a: code) -> { code }:
    match
      { $a == $b; } or { $b has name "x;y"; };
    return { $b };
  entity thing, owns code;""")
    assert parsed.types["code"].clauses == (("value", "string", '@regex("a;b,', 'c")'),)
    assert parsed.types["thing"].clauses == (("owns", "code"),)
    assert parsed.functions == {
        "same": 'fun same($a: code) -> { code }: match { $a == $b; } or { $b has name "x;y"; }; return { $b }'}


def test_building_a_fact_and_its_players():
    built = build(PERSON, """relation contract,
  sub bitemporal-fact,
  relates worker as subject @card(1..1),
  owns started_on @card(0..1);
""")
    contract, person = built["contract"], built["person"]
    assert issubclass(contract, Fact) and issubclass(person, Entity)
    assert contract.__name__ == "Contract" and person.key_field().label == "person-id"
    worker, started = contract.fields()["worker"], contract.fields()["started_on"]
    assert (worker.kind, worker.players) == (FieldKind.SUBJECT, (person,))
    assert (started.label, started.cardinality, started.value_type) == ("started_on", Cardinality.OPTIONAL, datetime)


@pytest.mark.parametrize("definition, message", [
    ("relation contract,\n  relates worker @card(1..1);\n", "doesn't subtype bitemporal-fact"),
    ("relation contract @abstract,\n  sub bitemporal-fact,\n  relates worker as subject @card(1..1);\n", "@abstract"),
    ("relation contract,\n  sub bitemporal-fact,\n  relates worker as subject @card(1..2);\n", "unexpected"),
    ("relation contract,\n  sub bitemporal-fact,\n  relates worker as subject @card(1..1),\n"
     "  owns person-id @unique;\n", "unexpected 'owns person-id @unique'"),
    ("relation contract,\n  sub bitemporal-fact,\n  relates worker as subject @card(1..1),\n"
     "  owns tql @card(1..1);\nattribute tql,\n value string;\n", "Python field"),
    ("relation contract,\n  sub bitemporal-fact,\n  relates worker as subject @card(1..1),\n"
     "  owns spell @card(1..1);\nattribute spell,\n value duration;\n", "supported value type"),
    ("relation contract,\n  sub bitemporal-fact,\n  relates boss as subject @card(1..1);\n", "no entity type plays"),
    ("relation contract,\n  sub bitemporal-fact,\n  owns person-id @card(1..1);\n", "Subject"),
])
def test_shapes_the_library_would_not_define_are_rejected(definition, message):
    with pytest.raises(SchemaMismatchError, match=message):
        build(PERSON, definition)


def test_a_missing_type_is_a_model_error():
    with pytest.raises(ModelError, match="no relation type 'contract'"):
        build(PERSON)
    with pytest.raises(SchemaMismatchError, match="'person' is entity type"):
        build(PERSON, label="person")
