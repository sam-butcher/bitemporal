from datetime import datetime, timedelta, timezone

import pandas
import pytest

from bitemporal import Entity, Fact, Interval, InvalidFactError, Key, Subject, Timeline, Version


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
