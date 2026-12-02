from datetime import datetime, timedelta, timezone

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from bitemporal import UNTIL_NEXT_CHANGE, GapError, Interval, InvalidFactError
from bitemporal.splice import (
    CurrentVersion,
    NewVersion,
    Patch,
    Replace,
    Retract,
    TimelineOverlay,
    WritePlan,
    earliest_start,
    end_of_change,
    plan_splice,
    resolve_window,
)

BASE = datetime(2026, 1, 1, tzinfo=timezone.utc)


def day(n: int | None) -> datetime | None:
    return None if n is None else BASE + timedelta(days=n)


def version(version_id: str, start: int, end: int | None, **content) -> CurrentVersion:
    return CurrentVersion(version_id, content, Interval(day(start), day(end)))


def new(start: int, end: int | None, **content) -> NewVersion:
    return NewVersion(content, Interval(day(start), day(end)))


def splice(current, change, valid_from, valid_to=UNTIL_NEXT_CHANGE):
    """Resolve the window as a write does, then plan."""
    return plan_splice(current, change, resolve_window(current, valid_from, valid_to))


# ------------------------------------------------------------------ worked examples

def test_correction_from_blog_post_2():
    # Hired 1 Jan at 100, open-ended; learn the rate was 211 from day 45.
    current = [version("v1", 0, None, employer="Acme", rate=100)]
    plan = splice(current, Patch({"rate": 211}), day(45))
    assert plan.closes == ("v1",)
    assert plan.inserts == (new(0, 45, employer="Acme", rate=100), new(45, None, employer="Acme", rate=211))


def test_role_player_change_from_blog_post_2():
    current = [version("v2", 0, 45, employer="Acme", rate=100), version("v3", 45, None, employer="Acme", rate=211)]
    plan = splice(current, Patch({"employer": "Globex", "rate": 250}), day(59))
    assert plan.closes == ("v3",)
    assert plan.inserts == (new(45, 59, employer="Acme", rate=211),
                            new(59, None, employer="Globex", rate=250))


def test_ending_a_fact():
    current = [version("v", 59, None, employer="Globex")]
    plan = plan_splice(current, Retract(), Interval(day(243), None))
    assert plan.closes == ("v",)
    assert plan.inserts == (new(59, 243, employer="Globex"),)


def test_insert_into_the_middle_of_a_timeline():
    # notes.md: 100 from 20 Mar to 20 May, 200 after; 150 from 20 Apr defaults to "until next change".
    current = [version("a", 78, 139, amount=100), version("b", 139, None, amount=200)]
    plan = splice(current, Patch({"amount": 150}), day(109))
    assert plan.closes == ("a",)
    assert plan.inserts == (new(78, 109, amount=100), new(109, 139, amount=150))


def test_retract_everything():
    current = [version("a", 0, 10, x=1), version("b", 10, None, x=2)]
    plan = splice(current, Retract(), None, None)
    assert plan.closes == ("a", "b") and plan.inserts == ()


def test_patch_spanning_several_versions_keeps_their_other_fields():
    current = [version("a", 0, 10, x=1, y="p"), version("b", 10, 20, x=2, y="q")]
    plan = plan_splice(current, Patch({"y": "z"}), Interval(day(5), day(15)))
    assert plan.closes == ("a", "b")
    assert plan.inserts == (new(0, 5, x=1, y="p"), new(5, 10, x=1, y="z"),
                            new(10, 15, x=2, y="z"), new(15, 20, x=2, y="q"))


def test_patch_that_changes_nothing_writes_nothing():
    plan = splice([version("a", 0, None, x=1)], Patch({"x": 1}), day(5))
    assert plan.is_empty


def test_no_coalescing_of_identical_neighbours():
    current = [version("a", 0, 10, x=1), version("b", 10, None, x=2)]
    plan = splice(current, Patch({"x": 1}), day(10))
    assert plan.inserts == (new(10, None, x=1),)  # "a" and the new version stay separate


def test_replace_into_an_empty_timeline_is_open_ended():
    assert splice([], Replace({"x": 1}), day(0)).inserts == (new(0, None, x=1),)


def test_replace_into_a_gap_runs_until_the_next_version():
    current = [version("a", 0, 10, x=1), version("b", 20, None, x=2)]
    plan = splice(current, Replace({"x": 9}), day(12))
    assert plan.closes == () and plan.inserts == (new(12, 20, x=9),)


def test_explicit_none_overrides_everything_later():
    current = [version("a", 0, 10, x=1), version("b", 10, None, x=2)]
    plan = plan_splice(current, Replace({"x": 9}), Interval(day(5), None))
    assert plan.closes == ("a", "b")
    assert plan.inserts == (new(0, 5, x=1), new(5, None, x=9))


def test_patching_a_gap_is_an_error_unless_skipped():
    current = [version("a", 0, 10, x=1), version("b", 20, None, x=2)]
    with pytest.raises(GapError, match="no version holds"):
        plan_splice(current, Patch({"x": 5}), Interval(day(5), None))
    plan = plan_splice(current, Patch({"x": 5}, on_gap="skip"), Interval(day(5), None))
    assert plan.inserts == (new(0, 5, x=1), new(5, 10, x=5), new(20, None, x=5))
    with pytest.raises(GapError):
        splice([], Patch({"x": 5}), day(0))


def test_end_of_change():
    current = [version("a", 0, 10), version("b", 20, None)]
    assert end_of_change(current, day(5)) == day(10)  # the end of the covering version
    assert end_of_change(current, day(12)) == day(20)  # in a gap: the next version's start
    assert end_of_change(current, day(25)) is None  # covered by an open version
    assert end_of_change([], day(0)) is None


def test_earliest_start():
    assert earliest_start([version("b", 20, None), version("a", 3, 10)]) == day(3)
    assert earliest_start([]) is None


def test_resolve_window():
    current = [version("a", 3, 10), version("b", 20, None)]
    assert resolve_window(current, day(5), UNTIL_NEXT_CHANGE) == Interval(day(5), day(10))
    assert resolve_window(current, day(5), day(7)) == Interval(day(5), day(7))
    assert resolve_window(current, day(5), None) == Interval(day(5), None)
    assert resolve_window(current, None, None) == Interval(day(3), None)  # retract everything
    assert resolve_window([], None, None) is None
    with pytest.raises(InvalidFactError, match="after"):
        resolve_window(current, day(5), day(5))


def test_invalid_changes():
    with pytest.raises(InvalidFactError, match="after"):
        Interval(day(5), day(5))
    with pytest.raises(InvalidFactError, match="on_gap"):
        Patch({"x": 1}, on_gap="ignore")


def test_replace_with_identical_content_writes_nothing():
    current = [version("a", 0, 10, x=1), version("b", 10, None, x=1)]
    assert plan_splice(current, Replace({"x": 1}), Interval(day(0), None)).is_empty
    assert splice(current, Replace({"x": 1}), day(5)).is_empty


def test_replace_leaves_versions_that_already_hold_the_content():
    # Over [0, ∞): "a" already says x=1 and is left alone; "b" and the gap become one new version.
    current = [version("a", 0, 10, x=1), version("b", 15, 20, x=2)]
    plan = plan_splice(current, Replace({"x": 1}), Interval(day(0), None))
    assert plan.closes == ("b",)
    assert plan.inserts == (new(10, None, x=1),)


# ------------------------------------------------------------------ properties

@st.composite
def timelines(draw):
    """Non-overlapping current versions, possibly with gaps, the last possibly open-ended."""
    points = sorted(draw(st.sets(st.integers(0, 30), max_size=10)))
    versions, i = [], 0
    while i + 1 < len(points):
        if draw(st.booleans()):
            versions.append(version(f"v{i}", points[i], points[i + 1], x=draw(st.integers(0, 2))))
        i += draw(st.sampled_from([1, 2]))
    if versions and draw(st.booleans()):
        last = versions[-1]
        if all(v.valid.start <= last.valid.start for v in versions):
            versions[-1] = CurrentVersion(last.id, last.content, Interval(last.valid.start, None))
    return versions


@st.composite
def changes(draw):
    kind = draw(st.sampled_from(["replace", "patch", "retract"]))
    start = draw(st.integers(-2, 32))
    if kind == "retract" and draw(st.booleans()):
        start = None
    end = draw(st.one_of(st.none(), st.integers(-1, 34), st.just(UNTIL_NEXT_CHANGE)))
    if start is None:  # retracting everything takes no end either
        end = None
    if isinstance(end, int) and start is not None and end <= start:
        end = start + 1
    change = {"replace": Replace({"x": 9}), "patch": Patch({"x": 7}), "retract": Retract()}[kind]
    return change, start, end


def content_at(versions, t):
    hits = [v.content for v in versions if v.valid.contains(t)]
    assert len(hits) <= 1, f"overlap at {t}"
    return hits[0] if hits else None


PROBES = [day(n) for n in range(-3, 36)] + [day(n) + timedelta(hours=12) for n in range(-3, 36)]


@settings(max_examples=500)
@given(timelines(), changes(), st.sampled_from(["error", "skip"]))
def test_splice_invariants(current, change_spec, on_gap):
    change, start, end = change_spec
    if isinstance(change, Patch):
        change = Patch(change.delta, on_gap=on_gap)
    window = resolve_window(current, day(start), end if end is UNTIL_NEXT_CHANGE else day(end))
    if window is None:  # retracting everything from an empty timeline
        assert start is None and not current
        return
    in_window = window.contains

    gap = any(in_window(t) and content_at(current, t) is None for t in PROBES)
    if isinstance(change, Patch) and change.on_gap == "error" and gap:
        with pytest.raises(GapError):
            plan_splice(current, change, window)
        return
    plan = plan_splice(current, change, window)

    by_id = {v.id: v for v in current}
    assert set(plan.closes) <= set(by_id)
    for closed_id in plan.closes:  # only versions in the window are superseded
        v = by_id[closed_id]
        assert any(v.valid.contains(t) and in_window(t) for t in PROBES)

    after = [v for v in current if v.id not in plan.closes] + [
        CurrentVersion(f"new{i}", n.content, n.valid) for i, n in enumerate(plan.inserts)]
    for t in PROBES:
        before_c, after_c = content_at(current, t), content_at(after, t)  # also asserts no overlap
        if not in_window(t):
            assert after_c == before_c, f"changed outside the window at {t}"
        elif isinstance(change, Replace):
            assert after_c == change.content
        elif isinstance(change, Retract):
            assert after_c is None
        else:
            assert after_c == (None if before_c is None else {**before_c, **change.delta})



def test_intervals_are_always_storable_spans():
    assert str(Interval(day(0))) == f"[{day(0).isoformat()}, ∞)"
    with pytest.raises(InvalidFactError):
        Interval(day(3), day(1))


# ------------------------------------------------------------------ composing changes in a transaction

def test_overlay_never_writes_a_version_that_a_later_change_supersedes():
    overlay = TimelineOverlay([version("v0", 0, None, x=1)])
    overlay.apply(Patch({"x": 2}), day(5), UNTIL_NEXT_CHANGE)
    second = overlay.apply(Patch({"x": 3}), day(10), UNTIL_NEXT_CHANGE)
    assert second.closes == ("added-2",)  # the [5, ∞) version the first patch added
    assert overlay.net_plan() == WritePlan(
        ("v0",), (new(0, 5, x=1), new(5, 10, x=2), new(10, None, x=3)))


def test_overlay_plans_each_change_against_the_previous_ones():
    overlay = TimelineOverlay([version("v0", 0, 10, x=1)])
    overlay.apply(Retract(), None, None)
    overlay.apply(Replace({"x": 2}), day(3), UNTIL_NEXT_CHANGE)  # the timeline is now empty, so open-ended
    assert overlay.net_plan() == WritePlan(("v0",), (new(3, None, x=2),))


def test_overlay_with_no_changes_plans_nothing():
    assert TimelineOverlay([version("v0", 0, None, x=1)]).net_plan().is_empty


@settings(max_examples=300)
@given(timelines(), st.lists(changes(), min_size=1, max_size=4))
def test_overlay_net_plan_matches_writing_each_change_in_turn(stored, change_specs):
    overlay = TimelineOverlay(stored)
    written = list(stored)
    for step, (change, start, end) in enumerate(change_specs):
        if isinstance(change, Patch):
            change = Patch(change.delta, on_gap="skip")
        valid_from, valid_to = day(start), end if end is UNTIL_NEXT_CHANGE else day(end)
        overlay.apply(change, valid_from, valid_to)
        plan = splice(written, change, valid_from, valid_to) if written or start is not None else WritePlan()
        written = [v for v in written if v.id not in plan.closes] + [
            CurrentVersion(f"step{step}-{i}", n.content, n.valid) for i, n in enumerate(plan.inserts)]
    net = overlay.net_plan()
    stored_ids = {v.id for v in stored}
    assert set(net.closes) <= stored_ids
    after = [v for v in stored if v.id not in net.closes] + [
        CurrentVersion(f"net{i}", n.content, n.valid) for i, n in enumerate(net.inserts)]
    for t in PROBES:
        assert content_at(after, t) == content_at(written, t)
