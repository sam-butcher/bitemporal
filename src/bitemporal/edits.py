"""Patch values that edit a sequence field rather than replace it (design §4.1).

``emp.patch(skills=Add("rust"), tags=Remove("temp"), valid_from=...)`` changes each version the patch
covers relative to that version's own elements, so versions with different sequences keep their
differences. As everywhere, a sequence's elements stay distinct and sorted.
"""

from __future__ import annotations

from typing import Any


class SequenceEdit:
    """Elements to add to, or remove from, a sequence field."""

    def __init__(self, *values: Any):
        if not values:
            raise TypeError(f"{type(self).__name__}() needs at least one value")
        self.values = values

    def __eq__(self, other: object) -> bool:
        return isinstance(other, SequenceEdit) and type(other) is type(self) and other.values == self.values

    def __hash__(self) -> int:
        return hash((type(self), self.values))

    def __repr__(self) -> str:
        return f"{type(self).__name__}({', '.join(map(repr, self.values))})"

    def with_values(self, values: tuple[Any, ...]) -> SequenceEdit:
        """The same edit of other (checked) values."""
        return type(self)(*values)

    def applied_to(self, elements: tuple[Any, ...]) -> tuple[Any, ...]:
        raise NotImplementedError


class Add(SequenceEdit):
    """Add these elements to a sequence field. An element it already has is skipped."""

    def applied_to(self, elements: tuple[Any, ...]) -> tuple[Any, ...]:
        return tuple(sorted({*elements, *self.values}))


class Remove(SequenceEdit):
    """Remove these elements from a sequence field. An element it doesn't have is ignored."""

    def applied_to(self, elements: tuple[Any, ...]) -> tuple[Any, ...]:
        return tuple(element for element in elements if element not in self.values)
