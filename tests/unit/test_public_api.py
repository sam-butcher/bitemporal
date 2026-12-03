import typing

import bitemporal
from bitemporal import Entity, Fact, Key, Subject


def test_public_classes_are_named_by_the_package():
    classes = [getattr(bitemporal, name) for name in bitemporal.__all__ if isinstance(getattr(bitemporal, name), type)]
    assert classes and all(cls.__module__ == "bitemporal" for cls in classes)
    assert repr(bitemporal.OverlapError) == "<class 'bitemporal.OverlapError'>"


def test_type_hints_still_resolve_on_public_classes_and_their_subclasses():
    for name in bitemporal.__all__:
        if isinstance(getattr(bitemporal, name), type):
            typing.get_type_hints(getattr(bitemporal, name))

    class Person(Entity):
        person_id: Key[str]

    class Contacts(Fact):
        person: Subject[Person]

    assert "person" in typing.get_type_hints(Contacts)


def test_the_package_exposes_nothing_public_beyond_its_api():
    assert all(name in bitemporal.__all__ or name.startswith("_") for name in vars(bitemporal))
