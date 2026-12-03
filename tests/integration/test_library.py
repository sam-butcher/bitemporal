"""Behaviour beyond the blog scenarios: errors, guards, polymorphic roles, value types."""

from collections.abc import Sequence
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from bitemporal import (
    UNSET,
    Add,
    ClockSkewError,
    Entity,
    EntityExistsError,
    EntityNotFoundError,
    Fact,
    FactBase,
    FactId,
    Field,
    GapError,
    InvalidFactError,
    Key,
    OverlapError,
    Remove,
    Role,
    Subject,
)

from .conftest import utc


class Person(Entity):
    person_id: Key[str]
    full_name: str
    nickname: str | None


class Organisation(Entity, abstract=True):
    name: Key[str]


class Company(Organisation):
    pass


class Charity(Organisation):
    charity_number: str


class Government(Entity):
    gov_id: Key[str]


class Club(Entity):
    club_id: Key[str]


class Employment(Fact):
    employee: Subject[Person]
    employer: Role[Organisation | Government]  # a supertype and an unrelated type
    manager: Role[Person] | None
    daily_rate: float
    note: str | None


class Membership(Fact):  # identified by two subjects
    member: Subject[Person]
    club: Subject[Club]
    grade: str


class Reading(Fact):  # every value type, and multi-valued fields
    club: Subject[Club]
    text: str
    count: int
    ratio: float
    flag: bool
    amount: Decimal
    on: date
    at: datetime
    tags: Sequence[str]
    sponsors: Sequence[Role[Company]]


class Trade(Fact):  # identified by an id: one buyer makes many trades
    trade_id: FactId[str]
    buyer: Role[Person]
    price: float


MODEL = [Employment, Membership, Reading, Trade, Company, Charity]


@pytest.fixture
def fb(fact_base):
    return fact_base(MODEL)


def test_migrate_is_repeatable(fb):
    assert fb.migrate() == []  # the generated schema reads back exactly as the database exports it


def test_entities_round_trip(fb):
    ref = fb.insert(Person(person_id="P-1", full_name='Zoë "Z" O\'Neil'))
    assert fb.load(ref) == Person(person_id="P-1", full_name='Zoë "Z" O\'Neil')
    charity = fb.insert(Charity(name="Oxfam", charity_number="202918"))
    assert fb.load(charity) == Charity(name="Oxfam", charity_number="202918")
    with pytest.raises(EntityNotFoundError):
        fb.load(Person.ref("nobody"))


def test_an_entity_is_inserted_once_and_then_updated_in_place(fb):
    alex = fb.insert(Person(person_id="P-1", full_name="Alex", nickname="Al"))
    with pytest.raises(EntityExistsError, match=r"Person.ref\('P-1'\) already exists"):
        fb.insert(Person(person_id="P-1", full_name="Alex"))
    assert fb.update(Person(person_id="P-1", full_name="Alexandra")) == alex
    assert fb.load(alex) == Person(person_id="P-1", full_name="Alexandra", nickname=None)
    with pytest.raises(EntityNotFoundError, match="insert it instead"):
        fb.update(Person(person_id="P-2", full_name="Sam"))


def test_role_played_by_supertype_and_union(fb, clock):
    alex = fb.insert(Person(person_id="P-1", full_name="Alex"))
    acme = fb.insert(Company(name="Acme"))
    oxfam = fb.insert(Charity(name="Oxfam", charity_number="1"))
    uk = fb.insert(Government(gov_id="UK"))
    emp = fb.timeline(Employment, employee=alex)
    emp.put(employer=acme, daily_rate=100, valid_from=utc(2026, 1, 1))
    clock.advance(timedelta(days=1))
    emp.patch(employer=oxfam, valid_from=utc(2026, 2, 1))
    clock.advance(timedelta(days=1))
    emp.patch(employer=uk, valid_from=utc(2026, 3, 1))
    assert [v.employer for v in emp.history()] == [Company.ref("Acme"), Charity.ref("Oxfam"), Government.ref("UK")]
    assert emp.get(valid_at=utc(2026, 2, 10)).employer.type is Charity  # concrete type, not Organisation


def test_optional_fields_and_unset(fb, clock):
    alex = fb.insert(Person(person_id="P-1", full_name="Alex"))
    sam = fb.insert(Person(person_id="P-2", full_name="Sam"))
    uk = fb.insert(Government(gov_id="UK"))
    emp = fb.timeline(Employment, employee=alex)
    emp.put(employer=uk, manager=sam, note="probation", daily_rate=1, valid_from=utc(2026, 1, 1))
    clock.advance(timedelta(days=1))
    emp.patch(manager=UNSET, note=None, valid_from=utc(2026, 6, 1))
    early, late = emp.history()
    assert (early.manager, early.note) == (sam, "probation")
    assert (late.manager, late.note) == (None, None)
    with pytest.raises(InvalidFactError, match="required"):
        emp.patch(daily_rate=UNSET, valid_from=utc(2026, 6, 1))


def test_several_subjects_identify_one_timeline(fb, clock):
    alex = fb.insert(Person(person_id="P-1", full_name="Alex"))
    chess, go = fb.insert(Club(club_id="chess")), fb.insert(Club(club_id="go"))
    fb.timeline(Membership, member=alex, club=chess).put(grade="novice", valid_from=utc(2026, 1, 1))
    clock.advance(timedelta(hours=1))
    # Overlapping in valid time is fine: a different club is a different timeline.
    fb.timeline(Membership, member=alex, club=go).put(grade="expert", valid_from=utc(2026, 1, 1))
    assert fb.get(Membership, member=alex, club=chess, valid_at=utc(2026, 5, 1)).grade == "novice"
    assert fb.get(Membership, member=alex, club=go, valid_at=utc(2026, 5, 1)).grade == "expert"
    with pytest.raises(InvalidFactError, match="identified by"):
        fb.timeline(Membership, member=alex)


def test_every_value_type_round_trips(fb):
    club = fb.insert(Club(club_id="c"))
    acme, globex = fb.insert(Company(name="Acme")), fb.insert(Company(name="Globex"))
    plus_two = timezone(timedelta(hours=2))
    values = dict(text='line one\nline "two" ünïcode', count=-42, ratio=0.1, flag=True, amount=Decimal("1234.5600"),
                  on=date(2026, 2, 28), at=datetime(2026, 2, 28, 23, 30, 0, 123456, tzinfo=plus_two),
                  tags=["b", "a"], sponsors=[acme, globex])
    fb.timeline(Reading, club=club).put(valid_from=utc(2026, 1, 1), **values)
    v = fb.get(Reading, club=club, valid_at=utc(2026, 1, 2))
    assert v.text == values["text"] and v.count == -42 and v.ratio == 0.1 and v.flag is True
    assert v.amount == Decimal("1234.56")
    assert v.on == date(2026, 2, 28)
    assert v.at == datetime(2026, 2, 28, 21, 30, 0, 123456, tzinfo=timezone.utc)
    assert sorted(v.tags) == ["a", "b"]
    assert set(v.sponsors) == {acme, globex}
    assert v.valid.start == datetime(2026, 1, 1, tzinfo=timezone.utc)


def test_sequence_fields(fb, clock):
    club = fb.insert(Club(club_id="c"))
    acme, globex = fb.insert(Company(name="Acme")), fb.insert(Company(name="Globex"))
    reading = fb.timeline(Reading, club=club)
    reading.put(text="t", count=1, ratio=1.0, flag=True, amount=Decimal(1), on=date(2026, 1, 1),
                at=utc(2026, 1, 1), tags=["b", "a"], sponsors=[acme], valid_from=utc(2026, 1, 1))
    clock.advance(timedelta(hours=1))
    assert reading.put(text="t", count=1, ratio=1.0, flag=True, amount=Decimal(1), on=date(2026, 1, 1),  # same set
                       at=utc(2026, 1, 1), tags=["a", "b"], sponsors=[acme], valid_from=utc(2026, 1, 1)).asserted == 0
    clock.advance(timedelta(hours=1))
    reading.patch(tags=Add("c"), sponsors=Remove(acme), valid_from=utc(2026, 2, 1))
    clock.advance(timedelta(hours=1))
    reading.patch(tags=Remove("b"), sponsors=Add(globex), valid_from=utc(2026, 3, 1))
    assert [(v.tags, v.sponsors) for v in reading.history()] == [
        (("a", "b"), (acme,)), (("a", "b", "c"), ()), (("a", "c"), (globex,))]


def test_a_fact_id_identifies_a_timeline(fb, clock):
    alex = fb.insert(Person(person_id="P-1", full_name="Alex"))
    fb.timeline(Trade, trade_id="T-1").put(buyer=alex, price=10, valid_from=utc(2026, 1, 1))
    fb.timeline(Trade, trade_id="T-2").put(buyer=alex, price=20, valid_from=utc(2026, 1, 1))
    clock.advance(timedelta(hours=1))
    fb.timeline(Trade, trade_id="T-1").patch(price=11, valid_from=utc(2026, 2, 1))
    assert [v.price for v in fb.timeline(Trade, trade_id="T-1").history()] == [10.0, 11.0]
    assert [v.trade_id for v in fb.find(Trade, buyer=alex, valid_at=utc(2026, 3, 1))] == ["T-1", "T-2"]
    with pytest.raises(InvalidFactError, match="identify the timeline"):
        fb.timeline(Trade, trade_id="T-1").patch(trade_id="T-3", valid_from=utc(2026, 3, 1))


def test_the_overlap_checks_match_versions_by_fact_id(fb, clock):
    alex = fb.insert(Person(person_id="P-1", full_name="Alex"))
    trade = fb.timeline(Trade, trade_id="T-1")
    trade.put(buyer=alex, price=10, valid_from=utc(2026, 1, 1))
    fb.query("""
        match $p isa person, has person-id "P-1";
        insert $t isa trade, links (buyer: $p), has trade-id "T-1", has price 99.0,
          has valid-from 2026-03-01T00:00:00Z, has system-from 2026-01-01T10:00:00Z;""", mode="write")
    assert [(v.invariant.name, v.fact_label) for v in fb.check()] == [("OVERLAP", "trade")]
    clock.advance(timedelta(hours=2))
    with pytest.raises(OverlapError):
        trade.patch(price=12, valid_from=utc(2026, 1, 1), valid_to=utc(2026, 2, 1))


def test_times_must_be_aware_datetimes(fb):
    alex = fb.insert(Person(person_id="P-1", full_name="Alex"))
    emp = fb.timeline(Employment, employee=alex)
    with pytest.raises(InvalidFactError, match="must be a timezone-aware datetime"):
        emp.put(employer=Company.ref("Acme"), daily_rate=1, valid_from=date(2026, 1, 1))
    with pytest.raises(InvalidFactError, match="must be a timezone-aware datetime"):
        emp.get(valid_at=date(2026, 1, 1))
    with pytest.raises(InvalidFactError, match="timezone"):
        emp.get(valid_at=datetime(2026, 1, 1))


def test_clock_guard(fb, clock):
    alex = fb.insert(Person(person_id="P-1", full_name="Alex"))
    uk = fb.insert(Government(gov_id="UK"))
    emp = fb.timeline(Employment, employee=alex)
    emp.put(employer=uk, daily_rate=1, valid_from=utc(2026, 1, 1))
    with pytest.raises(ClockSkewError):  # same instant
        emp.patch(daily_rate=2, valid_from=utc(2026, 2, 1))
    clock.set(utc(2025, 1, 1))
    with pytest.raises(ClockSkewError):  # earlier
        emp.patch(daily_rate=2, valid_from=utc(2026, 2, 1))
    assert len(emp.audit()) == 1
    clock.set(utc(2026, 1, 2))
    emp.retract()  # the latest system time is now only a system-to
    with pytest.raises(ClockSkewError):
        emp.put(employer=uk, daily_rate=2, valid_from=utc(2026, 1, 1))


def test_missing_entities_are_reported(fb):
    alex = fb.insert(Person(person_id="P-1", full_name="Alex"))
    with pytest.raises(EntityNotFoundError, match=r"Government.ref\('nowhere'\)"):
        fb.timeline(Employment, employee=alex).put(employer=Government.ref("nowhere"), daily_rate=1,
                                                   valid_from=utc(2026, 1, 1))
    uk = fb.insert(Government(gov_id="UK"))
    with pytest.raises(EntityNotFoundError, match=r"Person.ref\('ghost'\)"):
        fb.timeline(Employment, employee=Person.ref("ghost")).put(employer=uk, daily_rate=1,
                                                                   valid_from=utc(2026, 1, 1))


def test_patching_gaps(fb, clock):
    alex = fb.insert(Person(person_id="P-1", full_name="Alex"))
    uk = fb.insert(Government(gov_id="UK"))
    emp = fb.timeline(Employment, employee=alex)
    with pytest.raises(GapError):
        emp.patch(daily_rate=2, valid_from=utc(2026, 1, 1))
    emp.put(employer=uk, daily_rate=1, valid_from=utc(2026, 1, 1), valid_to=utc(2026, 2, 1))
    clock.advance(timedelta(hours=1))
    with pytest.raises(GapError):
        emp.patch(daily_rate=2, valid_from=utc(2026, 1, 15), valid_to=None)
    result = emp.patch(daily_rate=2, valid_from=utc(2026, 1, 15), valid_to=None, on_gap="skip")
    assert (result.superseded, result.asserted) == (1, 2)


def test_noop_writes_record_nothing(fb, clock):
    alex = fb.insert(Person(person_id="P-1", full_name="Alex"))
    uk = fb.insert(Government(gov_id="UK"))
    emp = fb.timeline(Employment, employee=alex)
    assert emp.retract().superseded == 0  # an empty timeline has nothing to retract
    emp.put(employer=uk, daily_rate=1, valid_from=utc(2026, 1, 1))
    clock.advance(timedelta(hours=1))
    with pytest.raises(InvalidFactError, match="valid_to needs a valid_from"):
        emp.retract(valid_to=utc(2026, 6, 1))
    assert emp.patch(daily_rate=1, valid_from=utc(2026, 3, 1)).superseded == 0
    assert emp.retract(valid_from=utc(2025, 1, 1), valid_to=utc(2025, 6, 1)).superseded == 0
    assert emp.put(employer=uk, daily_rate=1, valid_from=utc(2026, 1, 1), valid_to=None).superseded == 0
    assert len(emp.audit()) == 1


def test_overlap_check_rejects_a_corrupt_timeline(fb, clock):
    alex = fb.insert(Person(person_id="P-1", full_name="Alex"))
    uk = fb.insert(Government(gov_id="UK"))
    emp = fb.timeline(Employment, employee=alex)
    emp.put(employer=uk, daily_rate=1, valid_from=utc(2026, 1, 1))
    # A raw write that bypasses the library and leaves two current versions overlapping from 1 March.
    fb.query("""
        match $p isa person, has person-id "P-1"; $g isa government, has gov-id "UK";
        insert $v isa employment, links (employee: $p, employer: $g), has daily-rate 9.0,
          has valid-from 2026-03-01T00:00:00Z, has system-from 2026-01-01T10:00:00Z;""", mode="write")
    clock.advance(timedelta(hours=2))
    with pytest.raises(OverlapError):  # the write itself is fine, but the timeline it leaves is not
        emp.patch(daily_rate=2, valid_from=utc(2026, 1, 1), valid_to=utc(2026, 2, 1))
    assert len(emp.audit()) == 2  # rolled back


class Contractor(Entity):
    contractor_id: Key[str] = Field(name="staff-number")
    display: str = Field(name="display-name")


class Engagement(Fact):
    contractor: Subject[Contractor] = Field(name="engaged")
    client: Role[Organisation] = Field(name="engager")
    daily_rate: float = Field(name="day-rate")
    reference: str | None = Field(name="po-number")


def test_renamed_fields_round_trip(fact_base, clock):
    fb = fact_base([Engagement, Company])
    sam = fb.insert(Contractor(contractor_id="C-1", display="Sam"))
    acme = fb.insert(Company(name="Acme"))
    assert fb.load(sam) == Contractor(contractor_id="C-1", display="Sam")
    eng = fb.timeline(Engagement, contractor=sam)
    eng.put(client=acme, daily_rate=500, valid_from=utc(2026, 1, 1))
    clock.advance(timedelta(hours=1))
    eng.patch(reference="PO-9", valid_from=utc(2026, 2, 1))
    [jan, feb] = eng.history()
    assert jan.fact == Engagement(contractor=sam, client=acme, daily_rate=500.0, reference=None)
    assert feb.reference == "PO-9" and feb.client == acme
    rows = fb.query('match $e isa engagement, links (engaged: $c), has day-rate $r, has po-number "PO-9"; '
                    '$c has staff-number "C-1"; select $r;')
    assert [row.get("r").get_value() for row in rows] == [500.0]


def test_a_caller_owned_driver_is_shared_and_left_open(fb):
    from bitemporal import open_driver

    from .conftest import ADDRESS, PASSWORD, USERNAME
    driver = open_driver(ADDRESS, username=USERNAME, password=PASSWORD)
    try:
        with FactBase(driver, fb.database, MODEL) as other:
            other.insert(Person(person_id="P-9", full_name="Nine"))
        assert fb.load(Person.ref("P-9")).full_name == "Nine"
        assert driver.is_open()  # leaving the block didn't close a driver the caller owns
    finally:
        driver.close()


def test_closing_a_connected_fact_base_closes_its_driver(fact_base):
    fb = fact_base(MODEL)
    with fb:
        pass
    assert not fb.driver.is_open()
