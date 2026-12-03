"""Reading TypeQL ``define`` text into one :class:`Definition` per type, and the text of each function.

Two writers produce the text: TypeDB's schema export, and this library's own schema generation. They lay
statements out differently (the export puts ``sub`` among the clauses, the library puts it in the
header), so both are read into the same form here. Whitespace is collapsed, so that the two compare equal.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field

TYPE_KINDS = ("entity", "relation", "attribute")
ABSTRACT_ANNOTATION = "@abstract"
KEY_ANNOTATION = "@key"


@dataclass(frozen=True)
class Definition:
    """One type's definition: ``entity person, owns person-id @key, plays employment:employee;`` is
    kind ``entity``, label ``person``, and two clauses, each split into words. ``sub`` is a clause."""
    kind: str
    label: str
    annotations: tuple[str, ...]
    clauses: tuple[tuple[str, ...], ...]

    def typeql(self) -> str:
        """The definition as one TypeQL statement, without ``define`` or the closing ``;``."""
        head = " ".join([self.kind, self.label, *self.annotations])
        return ", ".join([head, *(" ".join(clause) for clause in self.clauses)])


@dataclass(frozen=True)
class SchemaDefinitions:
    """A schema's types by label, and its functions by name, each function as one line of TypeQL without
    ``define`` or the closing ``;``."""
    types: dict[str, Definition] = field(default_factory=dict)
    functions: dict[str, str] = field(default_factory=dict)


def parse_schema(schema: str) -> SchemaDefinitions:
    """The entity, relation and attribute definitions, and the functions, in ``define`` text. Anything
    else, such as a struct, is skipped."""
    parsed = SchemaDefinitions()
    statements = iter(_statements(schema))
    for statement in statements:
        kind, _, body = statement.partition(" ")
        if kind == "fun":
            parsed.functions[body.split("(")[0]] = "; ".join([statement, *_function_body(statements)])
        elif kind in TYPE_KINDS:
            definition = _definition(kind, body)
            parsed.types[definition.label] = definition
    return parsed


def _function_body(statements: Iterator[str]) -> list[str]:
    """The statements after a function's header, up to and including its ``return``."""
    body = []
    for statement in statements:
        body.append(statement)
        if statement.startswith("return"):
            break
    return body


def _statements(schema: str) -> list[str]:
    """Each statement, on one line, without its ``;`` or any ``define`` before it."""
    statements = []
    for text in _split(schema, ";"):
        words = text.split()
        while words and words[0] == "define":
            words.pop(0)
        if words:
            statements.append(" ".join(words))
    return statements


def _definition(kind: str, body: str) -> Definition:
    header, *clauses = (part.strip() for part in _split(body, ","))
    label, *rest = header.split()
    annotations = tuple(word for word in rest if word.startswith("@"))
    supertype = [("sub", rest[index + 1]) for index, word in enumerate(rest) if word == "sub"]
    return Definition(kind, label, annotations, tuple(supertype) + tuple(tuple(clause.split()) for clause in clauses))


def _split(text: str, separator: str) -> list[str]:
    """``text`` split at each ``separator`` outside a string literal, such as one in ``@regex(...)``."""
    parts, start, in_string, escaped = [], 0, False, False
    for index, char in enumerate(text):
        if escaped:
            escaped = False
        elif in_string and char == "\\":
            escaped = True
        elif char == '"':
            in_string = not in_string
        elif char == separator and not in_string:
            parts.append(text[start:index])
            start = index + 1
    parts.append(text[start:])
    return parts
