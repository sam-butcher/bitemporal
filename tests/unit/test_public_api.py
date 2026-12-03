import types
import typing

import bitemporal
from bitemporal import Entity, Fact, Key, Subject


def test_public_classes_and_functions_are_named_by_the_package():
    named = [getattr(bitemporal, name) for name in bitemporal.__all__
             if isinstance(getattr(bitemporal, name), (type, types.FunctionType))]
    assert {bitemporal.open_driver, bitemporal.Field, bitemporal.Fact} <= set(named)
    assert all(public.__module__ == "bitemporal" for public in named)
    assert repr(bitemporal.OverlapError) == "<class 'bitemporal.OverlapError'>"


def test_type_hints_still_resolve_on_the_public_api_and_subclasses():
    for name in bitemporal.__all__:
        if isinstance(getattr(bitemporal, name), type):
            typing.get_type_hints(getattr(bitemporal, name))

    class Person(Entity):
        person_id: Key[str]

    class Contacts(Fact):
        person: Subject[Person]

    assert "person" in typing.get_type_hints(Contacts)
    assert typing.get_type_hints(bitemporal.open_driver) and typing.get_type_hints(bitemporal.Field)


def test_the_package_exposes_nothing_public_beyond_its_api():
    assert all(name in bitemporal.__all__ or name.startswith("_") for name in vars(bitemporal))
