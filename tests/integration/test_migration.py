"""migrate(): changing a live schema as the model changes (design §3)."""

import pytest
from typedb.driver import TypeDBDriverException

from bitemporal import DestructiveChangeError, Entity, Fact, FactBase, Key, Subject

from .conftest import utc


class Person(Entity):
    person_id: Key[str]


class Job(Fact):
    worker: Subject[Person]
    rate: float


class JobWithNote(Fact, label="job"):
    worker: Subject[Person]
    rate: float
    note: str | None


class JobWithOptionalRate(Fact, label="job"):
    worker: Subject[Person]
    rate: float | None


class JobWithoutRate(Fact, label="job"):
    worker: Subject[Person]


def with_model(fb, *types):
    """The same database, with a later version of the model."""
    return FactBase(fb.driver, fb.database, types, clock=fb.clock)


def test_migrate_makes_only_the_changes_the_model_needs(fact_base):
    fb = fact_base([Job])  # migrated by the fixture
    assert fb.migrate() == []
    with_note = with_model(fb, JobWithNote)
    planned = with_note.migrate(dry_run=True)
    assert [str(change) for change in planned] == [
        "define attribute note, value string;", "define relation job, owns note @card(0..1);"]
    assert with_note.migrate(dry_run=True) == planned  # the dry run changed nothing
    assert with_note.migrate() == planned
    assert with_note.migrate() == []


def test_destructive_changes_need_permission_and_data_that_allows_them(fact_base):
    fb = fact_base([Job])
    fb.insert(Person(person_id="P-1"))
    fb.timeline(Job, worker=Person.ref("P-1")).put(rate=1, valid_from=utc(2026, 1, 1))
    assert [change.is_destructive for change in with_model(fb, JobWithOptionalRate).migrate()] == [False]
    without_rate = with_model(fb, JobWithoutRate)
    with pytest.raises(DestructiveChangeError, match="undefine owns rate from job"):
        without_rate.migrate()
    with pytest.raises(TypeDBDriverException, match="existing matching instances"):
        without_rate.migrate(allow_destructive=True)
    assert [str(change) for change in fb.migrate(allow_destructive=True)] == [  # every job has a rate
        "redefine relation job, owns rate @card(1..1);"]


def test_a_database_from_v0_2_is_upgraded(fact_base):
    fb = fact_base([Job])
    fb.query("redefine relation bitemporal-fact, relates subject @card(1..);", mode="schema")
    fb.query("undefine fact-id;", mode="schema")
    assert [(str(change), change.is_destructive) for change in fb.migrate()] == [
        ("define attribute fact-id @abstract;", False),
        ("redefine relation bitemporal-fact, relates subject @card(0..);", False)]
