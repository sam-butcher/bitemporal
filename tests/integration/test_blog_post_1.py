"""Acceptance test: the salary scenario from blog post 1 ("Bitemporal Modeling in TypeDB")."""

import pytest

from bitemporal import Entity, Fact, Key, Subject

from .conftest import utc


class Employee(Entity):
    employee_id: Key[str]
    full_name: str


class Salary(Fact):
    employee: Subject[Employee]
    amount: float


@pytest.fixture
def salary(fact_base, clock):
    fb = fact_base([Salary])
    alex = fb.insert(Employee(employee_id="E-1001", full_name="Alex Smith"))
    timeline = fb.timeline(Salary, employee=alex)
    clock.set(utc(2026, 1, 1, 9))
    timeline.put(amount=100.0, valid_from=utc(2026, 1, 1))  # hired at 100/day
    clock.set(utc(2026, 3, 15, 10))
    timeline.patch(amount=211.0, valid_from=utc(2026, 2, 15))  # correction: 211 from 15 Feb
    clock.set(utc(2026, 6, 1, 10))
    timeline.patch(amount=250.0, valid_from=utc(2026, 7, 1))  # planned raise from 1 July
    return fb, timeline


def rows(versions):
    def d(t):
        return None if t is None else t.date().isoformat()
    return [(v.amount, d(v.valid.start), d(v.valid.end), d(v.system.start), d(v.system.end)) for v in versions]


def test_full_history(salary):
    _, timeline = salary
    # The blog's table shows six rows, re-asserting the 100 version at 1 June. Its own write
    # pipeline only touches the version covering 1 July, which gives these five.
    assert rows(timeline.audit()) == [
        (100.0, "2026-01-01", None, "2026-01-01", "2026-03-15"),
        (100.0, "2026-01-01", "2026-02-15", "2026-03-15", None),
        (211.0, "2026-02-15", None, "2026-03-15", "2026-06-01"),
        (211.0, "2026-02-15", "2026-07-01", "2026-06-01", None),
        (250.0, "2026-07-01", None, "2026-06-01", None),
    ]
    assert [v.amount for v in timeline.history()] == [100.0, 211.0, 250.0]


def test_the_four_questions(salary):
    _, timeline = salary
    feb25 = utc(2026, 2, 25)
    # What do we believe the employee earned on 25 Feb?
    assert timeline.get(valid_at=feb25).amount == 211.0
    # What did we believe on 25 Feb, when payroll ran?
    then = timeline.get(valid_at=feb25, known_at=utc(2026, 2, 25, 12))
    assert then.amount == 100.0
    assert (then.system.start, then.system.end) == (utc(2026, 1, 1, 9), utc(2026, 3, 15, 10))
    # What did we believe on 20 Mar about 25 Feb?
    assert timeline.get(valid_at=feb25, known_at=utc(2026, 3, 20)).amount == 211.0
    # Was anyone paid at a rate we have since corrected?
    assert then.amount != timeline.get(valid_at=feb25).amount


def test_history_as_believed_in_the_past(salary):
    _, timeline = salary
    assert [(v.amount, v.valid.start, v.valid.end) for v in timeline.history(known_at=utc(2026, 4, 1))] == [
        (100.0, utc(2026, 1, 1), utc(2026, 2, 15)),
        (211.0, utc(2026, 2, 15), None),
    ]
    assert len(timeline.history(known_at=utc(2025, 12, 31))) == 0


def test_reconciliation_with_raw_typeql(salary):
    fb, _ = salary
    docs = fb.query("""
        match
          $e isa employee, has employee-id $id;
          $paid isa salary, links (employee: $e), has amount $paid-amt;
          $true isa salary, links (employee: $e), has amount $true-amt;
          true == holds-as-of($paid, 2026-02-25T00:00:00Z, 2026-02-25T12:00:00Z);
          true == holds-at($true, 2026-02-25T00:00:00Z);
          $paid-amt != $true-amt;
          let $delta = $true-amt - $paid-amt;
        fetch { "employee": $id, "paid-at": $paid-amt, "should-be": $true-amt, "adjustment": $delta };
    """)
    assert docs == [{"employee": "E-1001", "paid-at": 100.0, "should-be": 211.0, "adjustment": 111.0}]
