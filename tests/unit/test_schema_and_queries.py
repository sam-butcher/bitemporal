from collections.abc import Sequence
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from bitemporal import Entity, Fact, Field, Interval, InvalidFactError, Key, Model, Role, Subject
from bitemporal._driver import _error_codes
from bitemporal.queries import (
    latest_system_time_query,
    literal,
    overlapping_versions_query,
    read_versions_query,
    splice_query,
    timeline_pattern,
)
from bitemporal.records import TimelineKey
from bitemporal.schema import domain_schema, full_schema
from bitemporal.splice import NewVersion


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


def test_full_schema_includes_base_and_functions():
    schema = full_schema(Model([Employment, Company]))
    for part in ("relation bitemporal-fact @abstract", "fun holds-as-of", "fun holds-at",
                 "fun overlapping-current-facts"):
        assert part in schema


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


def test_splice_query_closes_by_iid_and_reuses_entity_variables():
    t = lambda m, d: datetime(2026, m, d, tzinfo=timezone.utc)
    alex, acme = Person.ref("P-1"), Company.ref("Acme")
    query, refs = splice_query(
        TimelineKey(Employment, {"employee": alex}), ["0x1f00"],
        [NewVersion({"employer": acme, "daily_rate": 100.0}, Interval(t(1, 1), t(2, 15))),
         NewVersion({"employer": acme, "daily_rate": 211.0}, Interval(t(2, 15)))],
        t(3, 15))
    assert refs == [alex, acme]  # in field order
    assert query == (
        'match\n'
        '  $e0 isa person, has person-id "P-1";\n'
        '  $e1 isa company, has name "Acme";\n'
        '  $c0 isa employment, iid 0x1f00;\n'
        'update\n'
        '  $c0 has system-to 2026-03-15T00:00:00Z;\n'
        'insert\n'
        '  $n0 isa employment, links (employee: $e0, employer: $e1),\n'
        '    has daily-rate 100.0,\n'
        '    has valid-from 2026-01-01T00:00:00Z,\n'
        '    has valid-to 2026-02-15T00:00:00Z,\n'
        '    has system-from 2026-03-15T00:00:00Z;\n'
        '  $n1 isa employment, links (employee: $e0, employer: $e1),\n'
        '    has daily-rate 211.0,\n'
        '    has valid-from 2026-02-15T00:00:00Z,\n'
        '    has system-from 2026-03-15T00:00:00Z;')


def test_interval():
    t = lambda d: datetime(2026, 1, d, tzinfo=timezone.utc)
    assert Interval(t(1), t(5)).contains(t(1)) and not Interval(t(1), t(5)).contains(t(5))
    assert Interval(t(1)).contains(t(31))
    assert Interval(t(1), t(5)).overlaps(Interval(t(4)))
    assert not Interval(t(1), t(5)).overlaps(Interval(t(5), t(6)))
    with pytest.raises(InvalidFactError):
        Interval(t(5), t(5))


def test_one_query_reads_attributes_and_players_fetching_only_player_keys():
    query = read_versions_query(Membership, [], ["club-id", "person-id"])
    assert "  try { $f has $attribute; };\n" in query
    assert ("  try { $f links ($role: $player); $player isa! $player-type, has $player-key; "
            "{ $player-key isa club-id; } or { $player-key isa person-id; }; };") in query
    assert "has $player-key; $player-key isa club-id; };" in read_versions_query(Membership, [], ["club-id"])


def test_each_filter_is_its_own_stage_so_their_variables_cannot_collide():
    query = read_versions_query(Membership, ["$f has $a;", "$a == 1;"], ["club-id"])
    assert query.startswith(
        "match\n  $f isa! membership;\nselect $f;\n"
        "match\n  $f has $a;\nselect $f;\n"
        "match\n  $a == 1;\nselect $f;\n"
        "match\n  try { $f has $attribute; };")


def test_overlap_check_calls_the_schema_function():
    query = overlapping_versions_query(TimelineKey(Membership, {"member": Person.ref("P-1"), "club": Club.ref("C")}))
    assert query.startswith("match\n  let $f, $other in overlapping-current-facts();\n  $f isa! membership")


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


def test_clock_guard_reads_both_system_timestamps_in_one_query():
    query = latest_system_time_query(TimelineKey(Membership, {"member": Person.ref("P-1"), "club": Club.ref("C")}))
    assert query.endswith(
        "{ $f has system-from $time; } or { $f has system-to $time; };\nreduce $latest = max($time);")
