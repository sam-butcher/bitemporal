"""Acceptance test: the employment scenario from blog post 2 ("Bitemporal Relations in TypeDB")."""

import pytest

from bitemporal import Entity, Fact, Key, Role, Subject

from .conftest import utc


class Person(Entity):
    person_id: Key[str]
    full_name: str


class Company(Entity):
    name: Key[str]


class Employment(Fact):
    employee: Subject[Person]
    employer: Role[Company]
    daily_rate: float


@pytest.fixture
def scenario(fact_base, clock):
    fb = fact_base([Employment])
    alex = fb.insert(Person(person_id="P-1001", full_name="Alex Smith"))
    acme = fb.insert(Company(name="Acme"))
    globex = fb.insert(Company(name="Globex"))
    emp = fb.timeline(Employment, employee=alex)

    clock.set(utc(2026, 1, 1, 9))  # 1. hired by Acme at 100/day
    emp.put(employer=acme, daily_rate=100.0, valid_from=utc(2026, 1, 1))
    clock.set(utc(2026, 3, 15, 10))  # 2. rate was 211 from 15 Feb
    emp.patch(daily_rate=211.0, valid_from=utc(2026, 2, 15))
    clock.set(utc(2026, 4, 1, 10))  # 4. actually at Globex, 250/day, since 1 Mar
    emp.patch(employer=globex, daily_rate=250.0, valid_from=utc(2026, 3, 1))
    clock.set(utc(2026, 8, 1, 10))  # 5. resigns; last day 31 Aug
    emp.end(utc(2026, 9, 1))
    return fb, emp, alex, acme, globex


def rows(versions):
    def d(t):
        return None if t is None else t.date().isoformat()
    return [(v.employer.key, v.daily_rate, d(v.valid.start), d(v.valid.end), d(v.system.start), d(v.system.end))
            for v in versions]


def test_six_versions_none_deleted(scenario):
    _, emp, *_ = scenario
    audit = sorted(emp.audit(), key=lambda v: (v.system.end is None, v.system.start, v.valid.start))
    assert rows(audit) == [  # the table from the post, row for row
        ("Acme", 100.0, "2026-01-01", None, "2026-01-01", "2026-03-15"),
        ("Acme", 211.0, "2026-02-15", None, "2026-03-15", "2026-04-01"),
        ("Globex", 250.0, "2026-03-01", None, "2026-04-01", "2026-08-01"),
        ("Acme", 100.0, "2026-01-01", "2026-02-15", "2026-03-15", None),
        ("Acme", 211.0, "2026-02-15", "2026-03-01", "2026-04-01", None),
        ("Globex", 250.0, "2026-03-01", "2026-09-01", "2026-08-01", None),
    ]


def test_who_employed_alex_on_20_march(scenario):
    _, emp, _, acme, globex = scenario
    assert emp.get(valid_at=utc(2026, 3, 20)).employer == globex  # believed now
    assert emp.get(valid_at=utc(2026, 3, 20), known_at=utc(2026, 3, 20, 12)).employer == acme  # believed then


def test_versions_carry_their_fact(scenario):
    _, emp, alex, _, globex = scenario
    v = emp.get(valid_at=utc(2026, 5, 1))
    assert v.fact == Employment(employee=alex, employer=globex, daily_rate=250.0)
    assert v.is_current and v.iid.startswith("0x")
    assert emp.get(valid_at=utc(2026, 9, 1)) is None  # after the last day


def test_who_was_on_acmes_books_when_payroll_ran(scenario):
    fb, *_ = scenario
    query = """
        match
          $c isa company, has name "Acme";
          $e isa employment, links (employee: $p, employer: $c);
          true == {pred};
        fetch {{ "employee": $p.full-name, "rate": $e.daily-rate }};
    """
    as_billed = query.format(pred="holds-as-of($e, 2026-03-25T00:00:00Z, 2026-03-25T12:00:00Z)")
    as_now = query.format(pred="holds-at($e, 2026-03-25T00:00:00Z)")
    assert fb.query(as_billed) == [{"employee": "Alex Smith", "rate": 211.0}]
    assert fb.query(as_now) == []


def test_billing_per_employer(scenario):
    fb, *_ = scenario
    rows_ = fb.query("""
        match
          $e isa employment, links (employer: $c), has daily-rate $rate;
          true == holds-as-of($e, 2026-03-25T00:00:00Z, 2026-03-25T12:00:00Z);
          $c has name $employer;
        reduce $headcount = count, $daily-cost = sum($rate) groupby $employer;
    """)
    assert [(r.get("employer").get_value(), r.get("headcount").try_get_value(), r.get("daily-cost").try_get_value())
            for r in rows_] == [("Acme", 1, 211.0)]


def test_wrong_person_retraction(scenario, clock):
    _, emp, *_ = scenario
    clock.set(utc(2026, 8, 2))
    result = emp.retract()
    assert (result.superseded, result.asserted) == (3, 0)
    assert len(emp.history()) == 0
    assert emp.get(valid_at=utc(2026, 3, 20)) is None
    # Every as-of query before the retraction still returns what it returned then.
    assert emp.get(valid_at=utc(2026, 3, 20), known_at=utc(2026, 8, 1, 12)).employer.key == "Globex"


def test_no_overlaps_in_the_database(scenario):
    fb, *_ = scenario
    assert fb.query("match let $a, $b in overlapping-current-facts();") == []
