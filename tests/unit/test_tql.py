from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from bitemporal import Entity, Fact, InvalidFactError, Key, ModelError, Subject, tql


class Person(Entity):
    person_id: Key[str]


class Salary(Fact):
    employee: Subject[Person]
    amount: float


MAR_20 = datetime(2026, 3, 20, tzinfo=timezone.utc)


def test_fragments_are_patterns_about_their_fact_type():
    assert Salary.tql.holds_at("$s", MAR_20) == "$s isa salary; true == holds-at($s, 2026-03-20T00:00:00Z);"
    noon_in_paris = datetime(2026, 3, 20, 13, tzinfo=timezone(timedelta(hours=1)))
    assert Salary.tql.holds_as_of("$s", MAR_20, noon_in_paris) == (
        "$s isa salary; true == holds-as-of($s, 2026-03-20T00:00:00Z, 2026-03-20T12:00:00Z);")


def test_fragments_check_their_inputs():
    with pytest.raises(InvalidFactError, match="not a TypeQL variable"):
        Salary.tql.holds_at("s; delete $x", MAR_20)
    with pytest.raises(InvalidFactError, match="timezone-aware"):
        Salary.tql.holds_at("$s", datetime(2026, 3, 20))


def test_literals():
    assert [tql.literal(v) for v in ["a \"b\"", True, 3, 2.5, Decimal("1.10"), date(2026, 1, 2), MAR_20]] == [
        '"a \\"b\\""', "true", "3", "2.5", "1.10dec", "2026-01-02", "2026-03-20T00:00:00Z"]
    with pytest.raises(InvalidFactError):
        tql.literal(float("nan"))
    with pytest.raises(InvalidFactError):
        tql.literal(object())


def test_tql_is_a_reserved_field_name():
    with pytest.raises(ModelError, match="reserved"):
        class Bad(Fact):
            employee: Subject[Person]
            tql: str
