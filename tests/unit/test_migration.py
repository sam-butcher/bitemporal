import pytest

from bitemporal import SchemaMismatchError
from bitemporal.definitions import parse_definitions
from bitemporal.migration import migration_queries, plan_migration

JOB = "relation job, relates worker as subject @card(1..1), owns name @card(1..1)"
LIVE = f"""define
attribute name, value string;
entity org @abstract, owns name @key;
entity company, sub org;
entity person;
{JOB}, owns note @card(0..1);
"""


def changes(wanted, live=LIVE):
    return plan_migration(parse_definitions(live), parse_definitions("define " + wanted))


def plan(wanted, live=LIVE):
    return [(str(change), change.is_destructive) for change in changes(wanted, live)]


def test_a_schema_that_already_matches_needs_no_changes():
    assert plan("entity company sub org; attribute name, value string;") == []


def test_new_types_and_capabilities_are_additive():
    assert plan(f"attribute rate, value double; {JOB}, owns note @card(0..1), owns rate @card(1..1);") == [
        ("define attribute rate, value double;", False),
        ("define relation job, owns rate @card(1..1);", False)]


def test_a_looser_card_is_additive_and_a_tighter_one_destructive():
    assert plan(f"{JOB}, owns note @card(0..);") == [("redefine relation job, owns note @card(0..);", False)]
    assert plan(f"{JOB}, owns note @card(1..1);") == [("redefine relation job, owns note @card(1..1);", True)]


def test_removals_and_type_level_changes_are_destructive():
    assert plan(f"{JOB};") == [("undefine owns note from job;", True)]
    assert plan("entity company sub person;") == [("redefine entity company, sub person;", True)]
    assert plan("attribute name, value integer;") == [("redefine attribute name, value integer;", True)]
    assert plan("entity person @abstract;") == [("define entity person @abstract;", True)]
    assert plan("entity org, owns name @key;") == [("undefine @abstract from org;", False)]


def test_swapping_key_for_card_removes_the_annotation_before_defining_the_new_one():
    swap = changes("entity org @abstract, owns name @card(1..1);")
    assert [str(change) for change in swap] == [
        "undefine @key from org owns name;", "define entity org, owns name @card(1..1);"]
    assert migration_queries(swap) == [
        "undefine @key from org owns name;", "define\n  entity org, owns name @card(1..1);"]


def test_all_defines_go_in_one_query_and_each_redefine_in_its_own():
    assert migration_queries(changes(
        "attribute rate, value double; relation job, relates worker as subject @card(1..1), "
        "owns name @card(0..1), owns note @card(0..), owns rate @card(1..1);")) == [
        "define\n  attribute rate, value double;\n  relation job, owns rate @card(1..1);",
        "redefine relation job, owns name @card(0..1);",
        "redefine relation job, owns note @card(0..);"]


def test_changes_the_library_never_makes_must_be_made_by_hand():
    with pytest.raises(SchemaMismatchError, match="change it by hand"):
        plan("entity job;")
    with pytest.raises(SchemaMismatchError, match="change it by hand"):
        plan("relation job, relates worker @card(1..1), owns name @card(1..1), owns note @card(0..1);")
