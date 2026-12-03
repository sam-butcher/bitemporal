"""Fact types named by TypeQL label, and classes built from the database's schema (design §3, §5.4)."""

import pytest

from bitemporal import Fact, FactBase, ModelError, SchemaMismatchError
from bitemporal._schema import domain_schema
from bitemporal._schema.definitions import parse_schema

from .conftest import utc
from .test_library import MODEL, Employment, Government, Person


@pytest.fixture
def fb(fact_base, clock):
    fb = fact_base(MODEL)
    alex = fb.insert(Person(person_id="P-1", full_name="Alex"))
    uk = fb.insert(Government(gov_id="UK"))
    fb.timeline(Employment, employee=alex).put(employer=uk, daily_rate=100, valid_from=utc(2026, 1, 1))
    return fb


def test_classes_built_from_the_schema_define_the_same_schema(fb, clock):
    adopted = FactBase(fb.driver, fb.database, [], clock=clock)
    for label in ("employment", "membership", "reading", "trade"):
        Fact.from_schema(adopted, label)
    assert defined_types(adopted) == defined_types(fb)


def defined_types(fact_base):
    """Each type the model defines, with its clauses in no particular order: the exported schema sorts
    them, while the library writes them in the order the Python fields are declared."""
    return {label: (d.kind, d.annotations, set(d.clauses))
            for label, d in parse_schema(domain_schema(fact_base.model)).types.items()}


def test_reading_and_writing_a_fact_type_by_label(fb, clock):
    adopted = FactBase(fb.driver, fb.database, [Person], clock=clock)  # entity classes, but no fact classes
    alex = Person.ref("P-1")
    version = adopted.get("employment", employee=alex, valid_at=utc(2026, 2, 1))
    assert (type(version.fact).__name__, version.employer.key, version.daily_rate) == ("Employment", "UK", 100.0)
    assert version.employee.type is Person  # the model's own class plays the role

    clock.set(utc(2026, 3, 1))
    adopted.timeline("employment", employee=alex).patch(daily_rate=120, valid_from=utc(2026, 3, 1))
    assert fb.get(Employment, employee=alex, valid_at=utc(2026, 3, 2)).daily_rate == 120.0


def test_a_built_class_is_kept_in_the_fact_bases_model(fb, clock):
    adopted = FactBase(fb.driver, fb.database, [], clock=clock)
    employment = Fact.from_schema(adopted, "employment")
    assert adopted.model.facts["employment"] is employment is Fact.from_schema(adopted, "employment")
    assert Fact.from_schema(fb, "employment") is Employment  # a model's own class wins


def test_strings_name_typeql_labels_only(fb):
    with pytest.raises(ModelError, match="no relation type 'Employment'"):
        fb.timeline("Employment", employee=Person.ref("P-1"))
    with pytest.raises(SchemaMismatchError, match="'person' is entity type"):
        fb.find("person", valid_at=utc(2026, 2, 1))
