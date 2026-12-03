from datetime import datetime, timezone

import pytest

from bitemporal import Entity, F, Fact, InvalidFactError, Key, Subject
from bitemporal.filters import Comparison, Conjunction, resolve
from bitemporal.queries import comparison_pattern, field_equals_pattern, recorded_at_pattern


class Worker(Entity):
    worker_id: Key[str]


class Contract(Fact):
    worker: Subject[Worker]
    rate: float
    started: datetime


def test_comparisons_and_conjunctions():
    assert (F.rate > 200) == Comparison("rate", ">", 200)
    both = (F.rate >= 1) & (F.rate != 5) & (F.started < datetime(2026, 1, 1, tzinfo=timezone.utc))
    assert isinstance(both, Conjunction) and [c.operator for c in both.comparisons] == [">=", "!=", "<"]


def test_resolve_coerces_values_and_rejects_what_it_cannot_compare():
    [rate] = resolve(Contract, F.rate > 200)
    assert (rate.field.label, rate.value) == ("rate", 200.0)
    with pytest.raises(InvalidFactError, match="no field"):
        resolve(Contract, F.salary > 1)
    with pytest.raises(InvalidFactError, match="compares attributes"):
        resolve(Contract, F.worker == Worker.ref("W"))
    with pytest.raises(InvalidFactError, match="expected a float"):
        resolve(Contract, F.rate > "high")
    with pytest.raises(InvalidFactError, match="takes comparisons"):
        resolve(Contract, True)


def test_filter_patterns():
    [rate] = resolve(Contract, F.rate <= 1)
    assert comparison_pattern(rate) == "$f has rate $value; $value <= 1.0;"
    fields = Contract.fields()
    assert field_equals_pattern(fields["rate"], 2.5) == "$f has rate 2.5;"
    assert field_equals_pattern(fields["worker"], Worker.ref("W-1")) == (
        '$f links (worker: $player); $player isa worker, has worker-id "W-1";')
    assert recorded_at_pattern(datetime(2026, 3, 15, tzinfo=timezone.utc)) == (
        "{ $f has system-from 2026-03-15T00:00:00Z; } or { $f has system-to 2026-03-15T00:00:00Z; };")


def test_conditions_cannot_be_joined_by_mistake():
    with pytest.raises(TypeError, match="not 'and'"):
        _ = (F.rate > 1) and (F.rate < 2)
    with pytest.raises(TypeError, match="not 'and'"):
        _ = 1 < F.rate < 5
    with pytest.raises(TypeError, match="unsupported operand"):
        _ = (F.rate > 1) & True
