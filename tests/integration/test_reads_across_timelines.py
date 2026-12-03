"""Reads across timelines (design §5.5), on blog post 2's scenario plus a second, uncorrected employee.

The blog post answers its headline questions with raw TypeQL; here the same answers come from
``find``, ``snapshot``, ``diff``, ``changes``, ``revisions`` and ``facts_about``.
"""

from datetime import datetime

import pytest

from bitemporal import F, Interval, InvalidFactError

from .conftest import utc
from .test_blog_post_2 import Company, Employment, Person

MAR_25 = utc(2026, 3, 25)
PAYROLL_RUN = utc(2026, 3, 25, 12)  # when Acme billed for 25 March


@pytest.fixture
def scenario(fact_base, clock):
    fb = fact_base([Employment])
    alex = fb.insert(Person(person_id="P-1001", full_name="Alex Smith"))
    sam = fb.insert(Person(person_id="P-1002", full_name="Sam Jones"))
    acme = fb.insert(Company(name="Acme"))
    globex = fb.insert(Company(name="Globex"))
    emp = fb.timeline(Employment, employee=alex)

    clock.set(utc(2026, 1, 1, 9))
    emp.put(employer=acme, daily_rate=100.0, valid_from=utc(2026, 1, 1))
    fb.timeline(Employment, employee=sam).put(employer=acme, daily_rate=300.0, valid_from=utc(2026, 1, 1))
    clock.set(utc(2026, 3, 15, 10))
    emp.patch(daily_rate=211.0, valid_from=utc(2026, 2, 15))
    clock.set(utc(2026, 4, 1, 10))
    emp.patch(employer=globex, daily_rate=250.0, valid_from=utc(2026, 3, 1))
    clock.set(utc(2026, 8, 1, 10))
    emp.end(utc(2026, 9, 1))
    return fb, alex, sam, acme, globex


def summary(versions):
    return [(v.employee.key, v.employer.key, v.daily_rate) for v in versions]


def test_who_was_on_acmes_books_when_payroll_ran(scenario):
    fb, *_, acme, _ = scenario
    as_billed = fb.find(Employment, employer=acme, valid_at=MAR_25, known_at=PAYROLL_RUN)
    assert summary(as_billed) == [("P-1001", "Acme", 211.0), ("P-1002", "Acme", 300.0)]
    assert summary(fb.find(Employment, employer=acme, valid_at=MAR_25)) == [("P-1002", "Acme", 300.0)]


def test_find_by_subject_and_by_comparison(scenario):
    fb, alex, *_ = scenario
    assert summary(fb.find(Employment, employee=alex, valid_at=utc(2026, 6, 1))) == [("P-1001", "Globex", 250.0)]
    assert summary(fb.find(Employment, valid_at=MAR_25, where=F.daily_rate > 260)) == [("P-1002", "Acme", 300.0)]
    in_band = (F.daily_rate >= 250) & (F.daily_rate < 300)
    assert summary(fb.find(Employment, valid_at=MAR_25, where=in_band)) == [("P-1001", "Globex", 250.0)]



def test_find_over_a_valid_interval(scenario):
    fb, _, _, acme, _ = scenario
    february = Interval(utc(2026, 2, 1), utc(2026, 3, 1))
    assert summary(fb.find(Employment, employer=acme, valid_during=february)) == [
        ("P-1001", "Acme", 100.0), ("P-1001", "Acme", 211.0), ("P-1002", "Acme", 300.0)]
    # Alex's 211 version ends on 1 March, so it doesn't overlap March: intervals are half-open.
    assert summary(fb.find(Employment, valid_during=Interval(utc(2026, 3, 1), utc(2026, 4, 1)))) == [
        ("P-1001", "Globex", 250.0), ("P-1002", "Acme", 300.0)]
    from_september = Interval(utc(2026, 9, 1))
    assert summary(fb.find(Employment, valid_during=from_september)) == [("P-1002", "Acme", 300.0)]
    assert summary(fb.find(Employment, valid_during=from_september, known_at=PAYROLL_RUN)) == [
        ("P-1001", "Acme", 211.0), ("P-1002", "Acme", 300.0)]  # before the move and the resignation
    with pytest.raises(InvalidFactError, match="exactly one of valid_at and valid_during"):
        fb.find(Employment, valid_at=MAR_25, valid_during=february)
    with pytest.raises(InvalidFactError, match="exactly one"):
        fb.find(Employment)
    with pytest.raises(InvalidFactError, match=r"valid_during\.start must be a timezone-aware datetime"):
        fb.find(Employment, valid_during=Interval(datetime(2026, 1, 1)))

def test_a_raw_match_pattern_cannot_collide_with_the_librarys_variables(scenario):
    fb, alex, *_ = scenario
    # $player and $attribute are also the names the library's own stages use.
    globex_staff = '$f links (employer: $player); $player has name "Globex", has $attribute;'
    assert summary(fb.find(Employment, employee=alex, valid_at=MAR_25, match=globex_staff)) == [
        ("P-1001", "Globex", 250.0)]


def test_find_rejects_filters_it_cannot_apply(scenario):
    fb, *_ = scenario
    with pytest.raises(InvalidFactError, match="no field"):
        fb.find(Employment, valid_at=MAR_25, salary=1)
    with pytest.raises(InvalidFactError, match="compares attributes"):
        fb.find(Employment, valid_at=MAR_25, where=F.employer == Company.ref("Acme"))
    with pytest.raises(InvalidFactError, match="None is not one"):
        fb.find(Employment, valid_at=MAR_25, employer=None)


def test_a_snapshot_reads_everything_at_one_point(scenario, clock):
    fb, alex, _, acme, _ = scenario
    billed = fb.snapshot(valid_at=MAR_25, known_at=PAYROLL_RUN)
    assert billed.get(Employment, employee=alex).daily_rate == 211.0
    assert summary(billed.find(Employment, employer=acme)) == [("P-1001", "Acme", 211.0), ("P-1002", "Acme", 300.0)]
    assert summary(billed.facts_about(alex)) == [("P-1001", "Acme", 211.0)]

    now = fb.snapshot(valid_at=MAR_25)  # known_at is fixed to the clock's time now
    clock.set(utc(2026, 9, 1))
    fb.timeline(Employment, employee=alex).retract()
    assert now.get(Employment, employee=alex).employer.key == "Globex"


def test_who_was_billed_to_the_wrong_employer(scenario):
    fb, *_ = scenario
    assert [(then.employer.key, now.employer.key)
            for then, now in fb.diff(Employment, valid_at=MAR_25, known_at=(PAYROLL_RUN, None))] == [("Acme", "Globex")]


def test_diff_pairs_with_none_where_a_belief_held_nothing(scenario):
    fb, *_ = scenario
    [(then, now)] = fb.diff(Employment, valid_at=utc(2026, 9, 15), known_at=(utc(2026, 7, 1), None))
    assert (then.employer.key, now) == ("Globex", None)  # alex's resignation was recorded on 1 August
    # Nothing was recorded between 1 and 2 March, so the two beliefs agree.
    assert fb.diff(Employment, valid_at=utc(2026, 2, 20), known_at=(utc(2026, 3, 1), utc(2026, 3, 2))) == []


def test_changes_lists_everything_one_correction_recorded(scenario):
    fb, *_ = scenario
    correction = fb.changes(system_at=utc(2026, 3, 15, 10))
    assert correction.at == utc(2026, 3, 15, 10)
    assert [(v.daily_rate, v.valid.start, v.valid.end) for v in correction.superseded] == [
        (100.0, utc(2026, 1, 1), None)]
    assert [(v.daily_rate, v.valid.start, v.valid.end) for v in correction.asserted] == [
        (100.0, utc(2026, 1, 1), utc(2026, 2, 15)), (211.0, utc(2026, 2, 15), None)]
    assert fb.changes(system_at=utc(2026, 3, 15, 11)).asserted == ()



def test_revisions_list_every_system_time_in_a_range(scenario):
    fb, *_ = scenario
    assert [(r.at, len(r.superseded), len(r.asserted)) for r in fb.revisions()] == [
        (utc(2026, 1, 1, 9), 0, 2),  # both hires
        (utc(2026, 3, 15, 10), 1, 2),  # the rate correction
        (utc(2026, 4, 1, 10), 1, 2),  # the move to Globex
        (utc(2026, 8, 1, 10), 1, 1),  # the resignation
    ]
    assert [r.at for r in fb.revisions(since=utc(2026, 3, 15, 10), until=utc(2026, 8, 1, 10))] == [
        utc(2026, 3, 15, 10), utc(2026, 4, 1, 10)]  # since is included, until isn't
    assert fb.revisions(since=utc(2026, 8, 1, 11)) == []
    assert fb.revisions(until=utc(2026, 3, 15, 10)) == [fb.changes(system_at=utc(2026, 1, 1, 9))]
    with pytest.raises(InvalidFactError, match="must be after"):
        fb.revisions(since=utc(2026, 5, 1), until=utc(2026, 5, 1))


def test_timelines_lists_every_timeline_ever_recorded(scenario, clock):
    fb, alex, sam, *_ = scenario
    clock.set(utc(2026, 9, 1, 10))
    fb.timeline(Employment, employee=sam).retract()
    handles = fb.timelines(Employment)
    assert [handle.identity for handle in handles] == [{"employee": alex}, {"employee": sam}]
    assert len(handles[1].history()) == 0  # retracted, but its versions are still recorded
    assert [handle.identity for handle in fb.timelines("employment")] == [{"employee": alex}, {"employee": sam}]


def test_believed_since_looks_through_versions_that_only_re_recorded_a_belief(scenario):
    fb, alex, *_ = scenario
    emp = fb.timeline(Employment, employee=alex)
    # 100 from 1 January was recorded on 1 January, and re-recorded over [1 Jan, 15 Feb) by the 15 March
    # correction; the belief itself never changed.
    assert emp.get(valid_at=utc(2026, 1, 10)).system.start == utc(2026, 3, 15, 10)
    assert emp.believed_since(valid_at=utc(2026, 1, 10)) == utc(2026, 1, 1, 9)
    # 211 from 15 February was recorded on 15 March, and re-recorded by the 1 April move to Globex.
    assert emp.believed_since(valid_at=utc(2026, 2, 20)) == utc(2026, 3, 15, 10)
    assert emp.believed_since(valid_at=utc(2026, 2, 20), known_at=utc(2026, 3, 1)) == utc(2026, 1, 1, 9)
    assert emp.believed_since(valid_at=utc(2026, 10, 1)) is None  # alex left on 1 September

def test_facts_about_an_entity(scenario):
    fb, alex, _, acme, _ = scenario
    assert [(v.employer.key, v.daily_rate) for v in fb.facts_about(alex)] == [
        ("Acme", 100.0), ("Acme", 211.0), ("Globex", 250.0)]
    assert [(v.employer.key, v.daily_rate) for v in fb.facts_about(alex, known_at=utc(2026, 3, 20))] == [
        ("Acme", 100.0), ("Acme", 211.0)]
    assert {v.employee.key for v in fb.facts_about(acme, known_at=PAYROLL_RUN)} == {"P-1001", "P-1002"}


def test_fragments_in_a_raw_query(scenario):
    fb, *_ = scenario
    query = f"""
        match
          $c isa company, has name "Acme";
          $e links (employee: $p, employer: $c);
          {Employment.tql.holds_as_of("$e", MAR_25, PAYROLL_RUN)}
        fetch {{ "employee": $p.full-name, "rate": $e.daily-rate }};
    """
    assert sorted(fb.query(query), key=lambda row: row["employee"]) == [
        {"employee": "Alex Smith", "rate": 211.0}, {"employee": "Sam Jones", "rate": 300.0}]
