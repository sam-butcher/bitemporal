import pytest

from bitemporal import DestructiveChangeError, SchemaMismatchError
from bitemporal._schema.definitions import parse_schema
from bitemporal._schema.migration import plan_migration

JOB = "relation job, relates worker as subject @card(1..1), owns name @card(1..1)"
LIVE = f"""define
attribute name, value string;
entity org @abstract, owns name @key;
entity company, sub org;
entity person;
{JOB}, owns note @card(0..1);
fun twice($x: integer) -> integer: match let $y = 2 * $x; return first $y;
"""


def migration(wanted, live=LIVE, functions=()):
    return plan_migration(parse_schema(live), parse_schema("define " + wanted), functions)


def plan(wanted, live=LIVE, functions=()):
    return [(str(change), change.is_destructive) for change in migration(wanted, live, functions).changes]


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
    assert plan("entity company;") == [("undefine sub org from company;", True)]
    assert plan("attribute name, value integer;") == [("redefine attribute name, value integer;", True)]
    assert plan("entity person @abstract;") == [("define entity person @abstract;", True)]
    assert plan("entity org, owns name @key;") == [("undefine @abstract from org;", False)]


def test_a_role_in_a_relation_the_wanted_schema_lacks_is_another_model_s_and_kept():
    assert plan("entity person;", live=LIVE + "entity person, plays job:worker;") == []
    assert plan(f"entity person; {JOB}, owns note @card(0..1);", live=LIVE + "entity person, plays job:worker;") == [
        ("undefine plays job:worker from person;", True)]


def test_the_library_s_functions_are_defined_redefined_or_removed_and_others_left_alone():
    fun = "fun twice($x: integer) -> integer: match let $y = 3 * $x; return first $y"
    assert plan(f"{fun};", functions=["twice"]) == [(f"redefine {fun};", False)]
    assert plan(f"{fun};") == []  # not the library's
    assert plan("", functions=["twice"]) == [("undefine fun twice;", False)]
    assert plan(f"{fun};", live="define", functions=["twice"]) == [(f"define {fun};", False)]


def test_annotations_are_removed_first_all_defines_are_one_query_and_each_redefine_its_own():
    assert migration("attribute rate, value double; entity org @abstract, owns name @card(1..1); "
                     "relation job, relates worker as subject @card(1..1), owns name @card(0..1), "
                     "owns note @card(0..), owns rate @card(1..1);").queries() == [
        "undefine @key from org owns name;",
        "define\n  attribute rate, value double;\n  entity org, owns name @card(1..1);\n"
        "  relation job, owns rate @card(1..1);",
        "redefine relation job, owns name @card(0..1);",
        "redefine relation job, owns note @card(0..);"]


def test_destructive_changes_are_listed_unless_allowed():
    swap = migration("entity org @abstract, owns name @card(1..1);")
    swap.check_allowed(allow_destructive=True)
    with pytest.raises(DestructiveChangeError, match="undefine @key from org owns name;\n  define entity org"):
        swap.check_allowed(allow_destructive=False)


@pytest.mark.parametrize("wanted", [
    "entity job;",  # a different kind of type
    "relation job, relates worker @card(1..1), owns name @card(1..1), owns note @card(0..1);",  # not a subject
    f"{JOB}, owns note;",  # no annotation, which the library never writes
    "attribute name;",  # no value type
])
def test_changes_the_library_never_makes_must_be_made_by_hand(wanted):
    with pytest.raises(SchemaMismatchError, match="make it by hand"):
        plan(wanted)
