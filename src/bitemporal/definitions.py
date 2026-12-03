"""Reading TypeQL ``define`` text into one :class:`Definition` per type.

Two writers produce the text: TypeDB's ``type_schema()`` export, and this library's own schema
generation. They lay statements out differently (the export puts ``sub`` among the clauses, the
library puts it in the header), so both are read into the same form here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

TYPE_KINDS = ("entity", "relation", "attribute")


@dataclass(frozen=True)
class Definition:
    """One type's definition: ``entity person, owns person-id @key, plays employment:employee;`` is
    kind ``entity``, label ``person``, and two clauses, each split into words. ``sub`` is a clause."""
    kind: str
    label: str
    annotations: tuple[str, ...]
    clauses: tuple[tuple[str, ...], ...]

    def typeql(self) -> str:
        """The definition as one TypeQL statement, without ``define``."""
        head = " ".join([self.kind, self.label, *self.annotations])
        return ", ".join([head, *(" ".join(clause) for clause in self.clauses)])


def parse_definitions(schema: str) -> dict[str, Definition]:
    """The entity, relation and attribute definitions in ``define`` text, by label. Anything else, such as
    a function, is skipped."""
    definitions = {}
    for statement in _statements(schema):
        kind, _, body = statement.partition(" ")
        if kind in TYPE_KINDS:
            definition = _definition(kind, body)
            definitions[definition.label] = definition
    return definitions


def _statements(schema: str) -> list[str]:
    """Each statement, on one line, with any ``define`` keyword before it removed."""
    statements = []
    for text in schema.split(";"):
        words = text.split()
        while words and words[0] == "define":
            words.pop(0)
        if words:
            statements.append(" ".join(words))
    return statements


def _definition(kind: str, body: str) -> Definition:
    header, *clauses = re.split(r",\s*", body)
    label, *rest = header.split()
    annotations = tuple(word for word in rest if word.startswith("@"))
    supertype = [("sub", rest[index + 1]) for index, word in enumerate(rest) if word == "sub"]
    return Definition(kind, label, annotations, tuple(supertype) + tuple(tuple(clause.split()) for clause in clauses))
