from collections.abc import Sequence
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from bitemporal import Entity, Fact, FactId, Field, Key, Model, Role, Subject
from bitemporal._driver import _error_codes
from bitemporal._queries import (
    literal,
    timeline_lock_key,
    timeline_pattern,
)
from bitemporal._records import TimelineKey
from bitemporal._schema import OVERLAP_FUNCTION, SAME_FACT_ID, SAME_SUBJECTS, domain_schema, wanted_schema
from bitemporal._schema.definitions import parse_schema


class Person(Entity):
    person_id: Key[str]
    full_name: str


class Organisation(Entity, abstract=True):
    name: Key[str]


class Company(Organisation):
    pass


class Charity(Organisation):
    pass


class Government(Entity):
    gov_id: Key[str]


class Club(Entity):
    club_id: Key[str]


class Employment(Fact):
    employee: Subject[Person]
    employer: Role[Organisation]  # shared supertype
    daily_rate: float


class Contract(Fact):
    worker: Subject[Person]
    payer: Role[Company | Charity | Government]  # union
    tags: Sequence[str]


class Membership(Fact):
    member: Subject[Person]
    club: Subject[Club]


def test_blog_post_2_schema():
    schema = domain_schema(Model([Employment, Company]))
    assert ("relation employment sub bitemporal-fact,\n"
            "    relates employee as subject @card(1..1),\n"
            "    relates employer @card(1..1),\n"
            "    owns daily-rate @card(1..1);") in schema
    assert ("entity person,\n    owns person-id @key,\n    owns full-name @card(1..1),\n"
            "    plays employment:employee;") in schema


def test_supertype_role_gives_only_the_supertype_plays():
    schema = domain_schema(Model([Employment, Company, Charity]))
    assert "entity organisation @abstract,\n    owns name @key,\n    plays employment:employer;" in schema
    assert "entity company sub organisation;" in schema
    assert "entity charity sub organisation;" in schema


def test_union_role_gives_each_player_its_own_plays():
    schema = domain_schema(Model([Contract]))
    for entity in ("company sub organisation", "charity sub organisation", "government"):
        assert f"entity {entity}," in schema
    assert schema.count("plays contract:payer") == 3
    assert "owns tags @card(0..)" in schema


def test_several_subject_roles():
    schema = domain_schema(Model([Membership]))
    assert "relates member as subject @card(1..1),\n    relates club as subject @card(1..1);" in schema


@pytest.mark.parametrize("value, value_type, expected", [
    ("Acme", str, '"Acme"'),
    ('say "hi" \\ ok', str, '"say \\"hi\\" \\\\ ok"'),
    ("Zoë", str, '"Zoë"'),
    (True, bool, "true"),
    (7, int, "7"),
    (100, float, "100.0"),
    (211.5, float, "211.5"),
    (1e21, float, "1000000000000000000000.0"),
    (1e-7, float, "0.0000001"),
    (Decimal("12.50"), Decimal, "12.50dec"),
    (date(2026, 2, 15), date, "2026-02-15"),
    (datetime(2026, 2, 15, tzinfo=timezone.utc), datetime, "2026-02-15T00:00:00Z"),
    (datetime(2026, 2, 15, 1, 30, 0, 5, tzinfo=timezone(timedelta(hours=1))), datetime,
     "2026-02-15T00:30:00.000005Z"),
])
def test_literals(value, value_type, expected):
    assert literal(value, value_type) == expected


def test_timeline_pattern():
    assert timeline_pattern(TimelineKey(Membership, {"member": Person.ref("P-1"), "club": Club.ref("C")})) == (
        '$f isa! membership, links (member: $s0, club: $s1);\n'
        '  $s0 isa person, has person-id "P-1";\n'
        '  $s1 isa club, has club-id "C";')


class Manager(Person):
    pass


class Supervision(Fact):
    manager: Subject[Person]
    report: Subject[Person]


def test_timeline_lock_key():
    assert timeline_lock_key(TimelineKey(Membership, {"member": Person.ref("P-1"), "club": Club.ref("C")})) == (
        'membership club=club:"C" member=person:"P-1"')
    # one entity, whichever type its Ref names
    assert timeline_lock_key(TimelineKey(Supervision, {"manager": Manager.ref("P-1"), "report": Person.ref("P-2")})) \
        == timeline_lock_key(TimelineKey(Supervision, {"manager": Person.ref("P-1"), "report": Person.ref("P-2")}))


def test_error_codes_are_read_from_messages():
    error = Exception("[STC2] Commit failed with isolation conflict.\nCaused: [SST1] Snapshot commit failed.")
    assert _error_codes(error) == {"STC2", "SST1"}


def test_field_name_overrides_the_typeql_label():
    class Worker(Entity):
        worker_id: Key[str] = Field(name="staff-number")
        full_name: str = Field(name="display-name")

    class Contract(Fact):
        worker: Subject[Worker] = Field(name="contractor")
        client: Role[Club] = Field(name="customer")
        daily_rate: float = Field(name="day-rate")

    schema = domain_schema(Model([Contract]))
    assert "attribute staff-number, value string;" in schema
    assert "attribute display-name, value string;" in schema
    assert "attribute day-rate, value double;" in schema
    assert "relates contractor as subject @card(1..1)" in schema and "relates customer @card(1..1)" in schema
    assert "plays contract:contractor" in schema and "plays contract:customer" in schema
    assert "daily-rate" not in schema and "worker-id" not in schema
    assert timeline_pattern(TimelineKey(Contract, {"worker": Worker.ref("W-1")})) == (
        '$f isa! contract, links (contractor: $s0);\n'
        '  $s0 isa worker, has staff-number "W-1";')


class Trade(Fact):
    trade_id: FactId[str]
    buyer: Role[Person]


def test_a_fact_id_subtypes_the_abstract_fact_id_attribute():
    assert "attribute trade-id sub fact-id, value string;" in domain_schema(Model([Trade]))
    assert timeline_pattern(TimelineKey(Trade, {"trade_id": "T-1"})) == '$f isa! trade, has trade-id "T-1";'
    assert timeline_lock_key(TimelineKey(Trade, {"trade_id": "T-1"})) == 'trade trade-id="T-1"'


def test_the_overlap_function_matches_timelines_in_the_ways_the_database_s_facts_are_identified():
    def same_timeline(*fact_types, live=()):
        live_types = parse_schema(domain_schema(Model(live))).types if live else {}
        function = wanted_schema(Model(fact_types), live_types).functions.get(OVERLAP_FUNCTION, "")
        return [name for name, condition in [("subjects", SAME_SUBJECTS), ("fact-id", SAME_FACT_ID)]
                if condition in function]

    assert same_timeline(Employment) == ["subjects"]
    assert same_timeline(Trade) == ["fact-id"]
    assert same_timeline(Employment, Trade) == ["subjects", "fact-id"]
    assert same_timeline(Trade, live=[Employment]) == ["subjects", "fact-id"]  # another model's facts count
    assert same_timeline(Person) == []  # no facts: no function, as neither branch would type-check
