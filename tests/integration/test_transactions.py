"""Several writes in one transaction: one system time, one commit, composed in memory."""

from datetime import timedelta

import pytest

from bitemporal import ConcurrentWriteError, EntityNotFoundError, GapError

from .conftest import utc
from .test_library import MODEL, Employment, Government, Person


@pytest.fixture
def fb(fact_base):
    return fact_base(MODEL)


@pytest.fixture
def people(fb):
    alex = fb.insert(Person(person_id="P-1", full_name="Alex"))
    sam = fb.insert(Person(person_id="P-2", full_name="Sam"))
    uk = fb.insert(Government(gov_id="UK"))
    return alex, sam, uk


def test_writes_to_several_timelines_share_one_system_time(fb, clock, people):
    alex, sam, uk = people
    with fb.transaction() as tx:
        first = tx.timeline(Employment, employee=alex).put(employer=uk, daily_rate=1, valid_from=utc(2026, 1, 1))
        clock.advance(timedelta(hours=1))  # the transaction's time was fixed when it started
        second = tx.timeline(Employment, employee=sam).put(employer=uk, daily_rate=2, valid_from=utc(2026, 1, 1))
    assert first.at == second.at == tx.system_time == utc(2026, 1, 1, 9)
    assert [v.system.start for v in fb.timeline(Employment, employee=sam).audit()] == [utc(2026, 1, 1, 9)]


def test_changes_to_one_timeline_compose_before_they_are_written(fb, people):
    alex, _, uk = people
    with fb.transaction() as tx:
        emp = tx.timeline(Employment, employee=alex)
        emp.put(employer=uk, daily_rate=1, valid_from=utc(2026, 1, 1))
        emp.patch(daily_rate=2, valid_from=utc(2026, 2, 1))  # supersedes part of the version just put
        emp.patch(daily_rate=3, valid_from=utc(2026, 3, 1))
    audit = fb.timeline(Employment, employee=alex).audit()
    assert [(v.daily_rate, v.valid.start) for v in audit] == [
        (1.0, utc(2026, 1, 1)), (2.0, utc(2026, 2, 1)), (3.0, utc(2026, 3, 1))]
    assert all(v.is_current for v in audit)  # nothing opened and closed at the same instant


def test_writes_are_only_seen_after_the_commit(fb, people):
    alex, _, uk = people
    emp = fb.timeline(Employment, employee=alex)
    with fb.transaction() as tx:
        tx.timeline(Employment, employee=alex).put(employer=uk, daily_rate=1, valid_from=utc(2026, 1, 1))
        assert len(emp.history()) == 0
    assert len(emp.history()) == 1


def test_concurrent_writes_to_one_timeline_conflict_even_when_they_change_no_version_in_common(fb, people):
    alex, _, uk = people
    with pytest.raises(ConcurrentWriteError), fb.transaction() as first:
        with fb.transaction() as second:  # commits while the first is open
            second.timeline(Employment, employee=alex).put(employer=uk, daily_rate=1, valid_from=utc(2026, 1, 1))
        # the first's snapshot predates the second's write, so it sees an empty timeline
        first.timeline(Employment, employee=alex).put(employer=uk, daily_rate=2, valid_from=utc(2026, 6, 1))
    assert [v.daily_rate for v in fb.timeline(Employment, employee=alex).history()] == [1.0]


def test_concurrent_writes_to_different_timelines_both_commit(fb, people):
    alex, sam, uk = people
    with fb.transaction() as first:
        with fb.transaction() as second:
            second.timeline(Employment, employee=alex).put(employer=uk, daily_rate=1, valid_from=utc(2026, 1, 1))
        first.timeline(Employment, employee=sam).put(employer=uk, daily_rate=2, valid_from=utc(2026, 1, 1))
    assert len(fb.timeline(Employment, employee=sam).history()) == 1


def test_an_exception_in_the_block_writes_nothing(fb, people):
    alex, sam, uk = people
    with pytest.raises(GapError), fb.transaction() as tx:
        tx.timeline(Employment, employee=alex).put(employer=uk, daily_rate=1, valid_from=utc(2026, 1, 1))
        tx.timeline(Employment, employee=sam).patch(daily_rate=2, valid_from=utc(2026, 1, 1))  # nothing to patch
    assert len(fb.timeline(Employment, employee=alex).audit()) == 0


def test_raw_queries_commit_with_the_library_writes(fb, people):
    *_, uk = people
    with fb.transaction() as tx:
        tx.raw.query('insert $p isa person, has person-id "P-3", has full-name "Kim";').resolve()
        tx.timeline(Employment, employee=Person.ref("P-3")).put(employer=uk, daily_rate=1, valid_from=utc(2026, 1, 1))
    assert fb.timeline(Employment, employee=Person.ref("P-3")).get(valid_at=utc(2026, 1, 2)).daily_rate == 1.0


def test_a_transaction_without_writes_commits_nothing(fb):
    with fb.transaction() as tx:
        assert tx.system_time == utc(2026, 1, 1, 9)


def test_a_transaction_is_only_usable_inside_its_block(fb, people):
    alex, _, uk = people
    with fb.transaction() as tx:
        writer = tx.timeline(Employment, employee=alex)
    with pytest.raises(RuntimeError, match="with block"):
        writer.put(employer=uk, daily_rate=1, valid_from=utc(2026, 1, 1))
    with pytest.raises(RuntimeError, match="with block"):
        fb.transaction().timeline(Employment, employee=alex).put(employer=uk, daily_rate=1, valid_from=utc(2026, 1, 1))


def test_entities_and_the_facts_about_them_are_written_in_one_commit(fb, people):
    _, _, uk = people
    with fb.transaction() as tx:
        kim = tx.insert(Person(person_id="P-9", full_name="Kim"))
        tx.timeline(Employment, employee=kim).put(employer=uk, daily_rate=3, valid_from=utc(2026, 1, 1))
        tx.update(Government(gov_id="UK"))
    assert fb.get(Employment, employee=kim, valid_at=utc(2026, 2, 1)).daily_rate == 3
    with pytest.raises(RuntimeError, match="abandoned"), fb.transaction() as tx:
        tx.insert(Person(person_id="P-10", full_name="Lee"))
        raise RuntimeError("abandoned")
    with pytest.raises(EntityNotFoundError):
        fb.load(Person.ref("P-10"))
