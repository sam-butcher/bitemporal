from collections.abc import Sequence
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from bitemporal import (
    Add,
    Entity,
    Fact,
    FactId,
    Field,
    InvalidFactError,
    Key,
    Model,
    ModelError,
    Ref,
    Remove,
    Role,
    Subject,
)
from bitemporal._coercion import coerce_content, coerce_identity
from bitemporal._fields import RESERVED_LABELS, Cardinality, FieldKind, class_label
from bitemporal._model import AttributeType
from bitemporal._records import TimelineKey
from bitemporal._schema import base_schema
from bitemporal._schema.definitions import parse_schema


class Person(Entity):
    person_id: Key[str]
    full_name: str
    nickname: str | None
    emails: Sequence[str]


class Organisation(Entity, abstract=True):
    name: Key[str]


class Company(Organisation):
    pass


class Charity(Organisation):
    charity_number: str


class Government(Entity):
    name: Key[str]


class Contacts(Fact):
    person: Subject[Person]
    emails: Sequence[str]


class Employment(Fact):
    employee: Subject[Person]
    employer: Role[Organisation | Government]
    manager: Role[Person] | None
    daily_rate: float
    note: str | None


def test_labels():
    assert class_label("Employment") == "employment"
    assert class_label("TradeBookEntry") == "trade-book-entry"
    assert Person.fields()["full_name"].label == "full-name"


def test_field_shapes():
    f = Employment.fields()
    assert (f["employee"].kind, f["employee"].cardinality, f["employee"].players) == (
        FieldKind.SUBJECT, Cardinality.ONE, (Person,))
    assert (f["employer"].kind, f["employer"].players) == (FieldKind.ROLE, (Organisation, Government))
    assert (f["manager"].cardinality, f["manager"].players) == (Cardinality.OPTIONAL, (Person,))
    assert (f["daily_rate"].kind, f["daily_rate"].value_type, f["daily_rate"].cardinality) == (
        FieldKind.ATTRIBUTE, float, Cardinality.ONE)
    assert Person.fields()["emails"].cardinality is Cardinality.MANY
    assert Person.fields()["person_id"].kind is FieldKind.KEY


def test_inherited_fields_and_supertypes():
    assert set(Charity.fields()) == {"name", "charity_number"}
    assert Charity.fields()["name"].declared_by is Organisation
    assert Charity.supertype() is Organisation
    assert Organisation.supertype() is None


def test_entity_values_are_coerced():
    p = Person(person_id="P-1", full_name="Alex", emails=["b@x", "a@x", "b@x"])
    assert p.nickname is None
    assert p.emails == ("a@x", "b@x")  # distinct and sorted, as TypeDB stores and returns them


def test_fact_values_are_coerced_and_checked():
    acme = Company.ref("Acme")
    e = Employment(employee=Person.ref("P-1"), employer=acme, daily_rate=100)
    assert e.daily_rate == 100.0 and isinstance(e.daily_rate, float)
    assert e.employer == Ref(Company, "Acme")
    assert e.identity() == {"employee": Person.ref("P-1")}
    assert e.content() == {"employer": acme, "manager": None, "daily_rate": 100.0, "note": None}


def test_entity_instance_is_accepted_as_a_role_player():
    alex = Person(person_id="P-1", full_name="Alex")
    e = Employment(employee=alex, employer=Government.ref("UK"), daily_rate=1.0)
    assert e.employee == Person.ref("P-1")


@pytest.mark.parametrize("values, message", [
    (dict(employer=Company.ref("Acme"), daily_rate=1.0), "employee is required"),
    (dict(employee=Person.ref("P-1"), employer=Person.ref("P-2"), daily_rate=1.0),
     "expected a Organisation | Government"),
    (dict(employee=Person.ref("P-1"), employer=Company.ref("Acme"), daily_rate="1"), "expected a float"),
    (dict(employee=Person.ref("P-1"), employer=Company.ref("Acme"), daily_rate=True), "expected a float"),
    (dict(employee=Person.ref("P-1"), employer=Company.ref("Acme"), daily_rate=float("inf")), "can't store"),
    (dict(employee=Person.ref("P-1"), employer=Company.ref("Acme"), daily_rate=1.0, salary=2), "no field"),
])
def test_invalid_fact_values(values, message):
    with pytest.raises(InvalidFactError, match=message):
        Employment(**values)


def test_datetimes_must_be_aware_and_are_normalised_to_utc():
    class Event(Fact):
        who: Subject[Person]
        at: datetime
        on: date

    plus_one = timezone(timedelta(hours=1))
    e = Event(who=Person.ref("P"), at=datetime(2026, 1, 1, 1, tzinfo=plus_one), on=date(2026, 1, 1))
    assert e.at == datetime(2026, 1, 1, tzinfo=timezone.utc) and e.at.tzinfo is timezone.utc
    with pytest.raises(InvalidFactError, match="timezone-aware"):
        Event(who=Person.ref("P"), at=datetime(2026, 1, 1), on=date(2026, 1, 1))
    with pytest.raises(InvalidFactError, match="expected a date"):
        Event(who=Person.ref("P"), at=e.at, on=e.at)


def test_abstract_entities_have_no_refs_or_instances():
    with pytest.raises(ModelError, match="abstract"):
        Organisation.ref("X")
    with pytest.raises(InvalidFactError, match="abstract"):
        Organisation(name="X")


def test_sequence_edits_are_checked_like_the_elements_they_carry():
    assert coerce_content(Contacts, {"emails": Add("a@x", "a@x")}, partial=True) == {"emails": Add("a@x")}
    with pytest.raises(InvalidFactError, match="only applies to a Sequence"):
        coerce_content(Employment, {"note": Add("x")}, partial=True)
    with pytest.raises(InvalidFactError, match="can only be patched"):
        coerce_content(Contacts, {"emails": Add("a@x")}, partial=False)
    with pytest.raises(InvalidFactError, match="expected str"):
        coerce_content(Contacts, {"emails": Remove(3)}, partial=True)


def test_coerce_identity_and_content():
    assert coerce_identity(Employment, {"employee": Person.ref("P")}) == {"employee": Person.ref("P")}
    with pytest.raises(InvalidFactError, match="identified by"):
        coerce_identity(Employment, {"employer": Company.ref("A")})
    assert coerce_content(Employment, {"daily_rate": 3}, partial=True) == {"daily_rate": 3.0}
    with pytest.raises(InvalidFactError, match="identify the timeline"):
        coerce_content(Employment, {"employee": Person.ref("Q")}, partial=True)


@pytest.mark.parametrize("body, message", [
    ("class X(Fact):\n    amount: float", r"Subject\[...\] roles or a FactId"),
    ("class X(Fact):\n    a: FactId[str]\n    b: FactId[str]\n    p: Role[Person]", "only one FactId"),
    ("class X(Fact):\n    a: FactId[str]\n    who: Subject[Person]", "not both"),
    ("class X(Fact):\n    a: FactId[str]\n    p: Role[Person] | None", "needs a required Role"),
    ("class X(Fact):\n    a: FactId[str] | None\n    p: Role[Person]", "can't be optional"),
    ("class X(Entity):\n    a: Key[str]\n    b: FactId[str]", "belongs on a Fact"),
    ("class X(Fact):\n    who: Subject[Person]\n    valid_from: str", "reserved"),
    ("class X(Fact):\n    who: Subject[Person]\n    content: str", "'content' is reserved"),
    ("class X(Fact):\n    who: Subject[Person]\n    identity: str", "'identity' is reserved"),
    ("class X(Entity):\n    a: Key[str]\n    fields: str", "'fields' is reserved"),
    ("class X(Entity):\n    a: Key[str]\n    tql: str", "'tql' is reserved"),
    ("class X(Fact):\n    who: Subject[Person]\n    id: Key[str]", "can't have a Key"),
    ("class X(Fact):\n    who: Subject[Person] | None", "exactly one entity"),
    ("class X(Fact):\n    who: Sequence[Subject[Person]]", "exactly one entity"),
    ("class X(Fact):\n    who: Subject[Person]\n    p: Role[Person | None]", "go outside the marker"),
    ("class X(Fact):\n    who: Subject[Person]\n    p: Role[Sequence[Person]]", "go outside the marker"),
    ("class X(Fact):\n    who: Subject[Person]\n    p: Role[Person] | Role[Company]", "inside one marker"),
    ("class X(Fact):\n    who: Subject[Person]\n    n: list[str]", "Sequence"),
    ("class X(Fact):\n    who: Subject[Person]\n    subject: Role[Person]", "reserved"),
    ("class X(Fact):\n    who: Subject[str]", "Entity subclasses"),
    ("class X(Fact):\n    who: Subject[Person]\n    n: complex", "attribute type must be"),
    ("class X(Fact):\n    who: Subject[Person]\n    n: Sequence[str] | None", "on its own"),
    ("class X(Entity):\n    name: str", "needs a Key"),
    ("class X(Entity):\n    a: Key[str]\n    b: Key[str]", "only one is supported"),
    ("class X(Entity):\n    a: Key[str]\n    p: Role[Person]", "belongs on a Fact"),
    ("class X(Employment):\n    pass", "subclassing a fact type"),
])
def test_invalid_models(body, message):
    with pytest.raises(ModelError, match=message):
        exec(body, globals())


def test_model_collects_players_and_supertypes():
    m = Model([Employment, Company, Charity])
    assert set(m.entities) == {"person", "organisation", "company", "charity", "government"}
    assert m.facts == {"employment": Employment}
    assert m.attributes["daily-rate"] == AttributeType(float, is_fact_id=False)
    assert m.fact_type("employment") is Employment
    with pytest.raises(ModelError, match="no fact type 'Employment'"):  # TypeQL labels only
        m.fact_type("Employment")


def test_model_rejects_attribute_type_conflicts():
    class A(Entity):
        code: Key[str]

    class B(Entity):
        code: Key[int]

    with pytest.raises(ModelError, match="TypeQL attribute types are global"):
        Model([A, B])


def test_a_fact_id_label_cannot_also_be_ordinary_content():
    class Trade(Fact):
        trade_id: FactId[str]
        buyer: Role[Person]

    class Settlement(Fact):
        payer: Subject[Person]
        trade_id: str

    with pytest.raises(ModelError, match=r"'trade-id' is .*FactId\[str\].*TypeQL attribute types are global"):
        Model([Trade, Settlement])


def test_the_reserved_labels_are_the_base_schema_s_types():
    assert set(parse_schema(base_schema()).types) == RESERVED_LABELS


def test_model_rejects_label_clashes():
    class Thing(Entity, label="person"):
        thing_id: Key[str]

    with pytest.raises(ModelError, match="both use the TypeQL label 'person'"):
        Model([Person, Thing])


def test_decimal_fields():
    class Price(Fact):
        item: Subject[Company]
        amount: Decimal

    assert Price(item=Company.ref("A"), amount=3).amount == Decimal(3)


def test_instances_are_immutable():
    alex = Person(person_id="P-1", full_name="Alex")
    with pytest.raises(AttributeError, match="immutable"):
        alex.full_name = "Sam"
    e = Employment(employee=alex, employer=Company.ref("Acme"), daily_rate=1)
    with pytest.raises(AttributeError, match="immutable"):
        del e.daily_rate


def test_key_labels_cover_only_types_that_can_play_the_facts_roles():
    class Club(Entity):
        club_id: Key[str]

    model = Model([Employment, Charity, Club])
    # Organisation is abstract; its subtypes in the model share its `name` key. Club plays no role here.
    assert model.key_labels(Employment) == ["name", "person-id"]


def test_field_name_is_validated():
    with pytest.raises(ModelError, match="not a valid TypeQL label"):
        Field(name="day rate")
    with pytest.raises(ModelError, match="needs a type annotation"):
        class Untyped(Entity):
            thing_id: Key[str]
            rate = Field(name="rate")
    with pytest.raises(ModelError, match="both use the TypeQL label 'rate'"):
        class Clash(Entity):
            thing_id: Key[str]
            rate: float
            other: float = Field(name="rate")
    with pytest.raises(ModelError, match="reserved"):
        class Sneaky(Fact):
            who: Subject[Person]
            when: datetime = Field(name="valid-from")
        Model([Sneaky])
    with pytest.raises(ModelError, match="role name 'subject' is reserved"):
        class Sneakier(Fact):
            who: Subject[Person] = Field(name="subject")


def test_timelines_sort_by_fact_type_label_then_identity_values():
    class Invoice(Fact):
        number: FactId[int]
        payer: Role[Person]

    nine, ten = TimelineKey(Invoice, {"number": 9}), TimelineKey(Invoice, {"number": 10})
    contacts = TimelineKey(Contacts, {"person": Person.ref("P")})
    assert sorted([ten, nine, contacts]) == [contacts, nine, ten]  # 9 before 10, as values rather than text
