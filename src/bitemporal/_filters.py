"""Conditions on a fact's attributes for ``find(..., where=...)``: ``(F.daily_rate > 200) & (F.note == "x")``.

``F.<field>`` names a field; comparing it with a value gives a :class:`Comparison`, and ``&`` joins
comparisons into a :class:`Conjunction`. As in pandas, ``&`` binds more tightly than comparisons, so
each comparison it joins needs its own parentheses. A condition has no truth value, so ``and`` and
chained comparisons such as ``1 < F.x < 5`` raise rather than quietly dropping a comparison.

Nothing here touches TypeQL: :func:`resolve` checks a condition against a fact type, and the query
module renders what it returns.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from ._errors import InvalidFactError
from ._fields import FieldInfo
from ._records import Fact
from ._values import coerce_value

Operator = Literal["==", "!=", "<", "<=", ">", ">="]


class _ConditionOperators:
    """``&`` joins conditions; truth testing is an error."""

    def __and__(self, other: object) -> Conjunction:
        if not isinstance(other, (Comparison, Conjunction)):
            return NotImplemented
        return Conjunction((*comparisons_in(self), *comparisons_in(other)))  # type: ignore[arg-type]

    def __bool__(self) -> bool:
        raise TypeError("a where= condition has no truth value: join comparisons with &, not 'and', "
                        "and write 1 < F.x < 5 as (F.x > 1) & (F.x < 5)")


@dataclass(frozen=True)
class Comparison(_ConditionOperators):
    """``F.<field_name> <operator> <value>``. On a sequence field, it holds if any element compares so."""
    field_name: str
    operator: Operator
    value: Any


@dataclass(frozen=True)
class Conjunction(_ConditionOperators):
    """Comparisons that must all hold."""
    comparisons: tuple[Comparison, ...]


Condition = Comparison | Conjunction


class FieldReference:
    """``F.<name>``: a field, waiting to be compared with a value."""

    def __init__(self, name: str):
        self._name = name

    def __repr__(self) -> str:
        return f"F.{self._name}"

    def __eq__(self, value: object) -> Comparison:  # type: ignore[override]
        return Comparison(self._name, "==", value)

    def __ne__(self, value: object) -> Comparison:  # type: ignore[override]
        return Comparison(self._name, "!=", value)

    def __lt__(self, value: Any) -> Comparison:
        return Comparison(self._name, "<", value)

    def __le__(self, value: Any) -> Comparison:
        return Comparison(self._name, "<=", value)

    def __gt__(self, value: Any) -> Comparison:
        return Comparison(self._name, ">", value)

    def __ge__(self, value: Any) -> Comparison:
        return Comparison(self._name, ">=", value)

    __hash__ = None  # type: ignore[assignment]


class _FieldNamespace:
    def __getattr__(self, name: str) -> FieldReference:
        if name.startswith("_"):
            raise AttributeError(name)
        return FieldReference(name)


F = _FieldNamespace()
"""Names a field in a ``where=`` condition: ``F.daily_rate > 200``."""


@dataclass(frozen=True)
class ResolvedComparison:
    """A comparison checked against a fact type: the attribute it reads, and its value coerced to suit."""
    field: FieldInfo
    operator: Operator
    value: Any


def comparisons_in(condition: Condition) -> tuple[Comparison, ...]:
    return condition.comparisons if isinstance(condition, Conjunction) else (condition,)


def resolve(fact_type: type[Fact], condition: Condition) -> list[ResolvedComparison]:
    """Check every comparison against ``fact_type``'s attributes, coercing its value."""
    if not isinstance(condition, (Comparison, Conjunction)):
        raise InvalidFactError(f"where= takes comparisons such as F.daily_rate > 200, got {condition!r}")
    return [_resolve_comparison(fact_type, comparison) for comparison in comparisons_in(condition)]


def _resolve_comparison(fact_type: type[Fact], comparison: Comparison) -> ResolvedComparison:
    field_path = f"{fact_type.__name__}.{comparison.field_name}"
    field = fact_type.fields().get(comparison.field_name)
    if field is None:
        raise InvalidFactError(f"{fact_type.__name__} has no field '{comparison.field_name}'")
    if field.is_role:
        raise InvalidFactError(f"{field_path}: where= compares attributes; filter on a role with "
                               f"{comparison.field_name}=<entity> instead")
    assert field.value_type is not None
    return ResolvedComparison(field, comparison.operator, coerce_value(comparison.value, field.value_type, field_path))
