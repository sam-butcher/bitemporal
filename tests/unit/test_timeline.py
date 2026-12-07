from datetime import datetime, timedelta, timezone

import pandas
import pytest

from bitemporal import Entity, Fact, Interval, InvalidFactError, Key, Subject, Timeline, Version
from bitemporal._timeline import belief_start


class Person(Entity):
    person_id: Key[str]


class Rate(Fact):
    person: Subject[Person]
    amount: float


T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
day = lambda n: T0 + timedelta(days=n)
alex = Person.ref("P-1")


def version(amount, start, end, iid):
    return Version(Rate(person=alex, amount=amount), Interval(day(start), end and day(end)), Interval(day(100)), iid)


def test_a_timeline_is_its_versions_in_valid_time_order():
    later, earlier = version(2, 10, None, "b"), version(1, 0, 10, "a")
    tl = Timeline([later, earlier])
    assert list(tl) == [earlier, later] and tl == Timeline([earlier, later]) and len(tl) == 2
    assert tl[0] is earlier and tl[-1] is later
    assert isinstance(tl[1:], Timeline) and list(tl[1:]) == [later]


def test_at_finds_the_version_holding_at_a_valid_time():
    tl = Timeline([version(1, 0, 10, "a"), version(2, 15, None, "b")])
    assert tl.at(day(0)).amount == 1
    assert tl.at(day(10)) is None  # half-open: the first version ends at day 10, and nothing holds until 15
    assert tl.at(day(500)).amount == 2
    assert tl.at(day(-1)) is None
    with pytest.raises(InvalidFactError, match="timezone"):
        tl.at(datetime(2026, 1, 1))


def test_to_rows_flattens_each_version():
    assert Timeline([version(1, 0, 10, "a")]).to_rows() == [{
        "person": alex, "amount": 1.0,
        "valid_from": day(0), "valid_to": day(10), "system_from": day(100), "system_to": None,
    }]


def test_to_pandas_gives_one_row_per_version_with_utc_time_columns():
    frame = Timeline([version(1, 0, 10, "a"), version(2, 10, None, "b")]).to_pandas()
    assert list(frame.columns) == ["person", "amount", "valid_from", "valid_to", "system_from", "system_to"]
    assert list(frame["amount"]) == [1.0, 2.0] and frame["person"][0] == alex
    assert all(str(frame[column].dt.tz) == "UTC" for column in ["valid_from", "valid_to", "system_from", "system_to"])
    assert frame["valid_to"][0] == day(10) and pandas.isna(frame["valid_to"][1])
    assert list(Timeline([]).to_pandas().columns) == ["valid_from", "valid_to", "system_from", "system_to"]


def test_coalesced_merges_adjacent_versions_with_equal_content():
    tl = Timeline([version(1, 0, 10, "a"), version(1, 10, 20, "b"), version(2, 20, 30, "c"),
                   version(2, 35, None, "d")])
    assert [(p.amount, p.valid) for p in tl.coalesced()] == [
        (1, Interval(day(0), day(20))), (2, Interval(day(20), day(30))), (2, Interval(day(35)))]  # a gap splits
    assert Timeline([]).coalesced() == []


def test_gaps_are_the_valid_time_in_which_the_fact_did_not_hold():
    tl = Timeline([version(1, 0, 10, "a"), version(2, 15, 20, "b"), version(3, 20, 30, "c")])
    assert tl.gaps() == [Interval(day(10), day(15))]
    assert tl.gaps(within=Interval(day(-5), day(12))) == [Interval(day(-5), day(0)), Interval(day(10), day(12))]
    assert tl.gaps(within=Interval(day(25))) == [Interval(day(30))]  # open-ended: never held after day 30
    assert tl.gaps(within=Interval(day(16), day(28))) == []
    assert Timeline([version(1, 0, None, "a")]).gaps(within=Interval(day(-1))) == [Interval(day(-1), day(0))]
    assert Timeline([]).gaps() == [] and Timeline([]).gaps(within=Interval(day(0))) == [Interval(day(0))]
    with pytest.raises(InvalidFactError, match="timezone-aware"):
        tl.gaps(within=Interval(datetime(2026, 1, 1)))


def recorded(amount, start, end, system_start, system_end, iid):
    return Version(Rate(person=alex, amount=amount), Interval(day(start), end and day(end)),
                   Interval(day(system_start), system_end and day(system_end)), iid)


def test_a_belief_starts_when_it_was_first_recorded_not_when_its_version_was():
    audit = [
        recorded(1, 0, None, 1, 5, "a"),     # day 1: 1 from day 0 onwards
        recorded(1, 0, 10, 5, None, "b"),    # day 5: a change from day 10 re-records 1 over [0, 10)
        recorded(2, 10, None, 5, 8, "c"),
        recorded(3, 10, None, 8, None, "d"),  # day 8: corrected to 3
    ]
    assert belief_start(audit, day(3), None) == day(1)  # looks through the re-recording on day 5
    assert belief_start(audit, day(12), None) == day(8)
    assert belief_start(audit, day(12), day(6)) == day(5)
    assert belief_start(audit, day(-1), None) is None
    assert belief_start(audit, day(3), day(0)) is None  # nothing was believed yet
