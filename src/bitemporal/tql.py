"""TypeQL fragments for writing your own queries (design §5.6, escape hatch 2).

``Employment.tql.holds_as_of("$e", valid_at, known_at)`` gives a pattern to drop into a query, and
:func:`literal` formats a Python value as a TypeQL literal. Fragments are checked like any other input:
times must be timezone-aware, and variables must be TypeQL variable names.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from . import _queries
from ._errors import InvalidFactError
from ._values import coerce_value, utc_instant

if TYPE_CHECKING:
    from ._records import Fact

_VARIABLE = re.compile(r"\$[A-Za-z_][A-Za-z0-9_-]*")
_LITERAL_TYPES = (bool, int, float, Decimal, str, datetime, date)  # bool before int, datetime before date


def literal(value: Any) -> str:
    """``value`` as a TypeQL literal: a string, boolean, integer, double, decimal, date or ``datetime-tz``."""
    value_type = next((candidate for candidate in _LITERAL_TYPES if isinstance(value, candidate)), None)
    if value_type is None:
        raise InvalidFactError(f"no TypeQL literal for {value!r}")
    return _queries.literal(coerce_value(value, value_type, "value"), value_type)


class TypeQLFragments:
    """Patterns about one fact type, for a variable of the caller's choosing."""

    def __init__(self, fact_type: type[Fact]):
        self._fact_type = fact_type

    def __repr__(self) -> str:
        return f"{self._fact_type.__name__}.tql"

    def holds_at(self, variable: str, valid_at: datetime) -> str:
        """``variable`` is a version of this fact type that holds at ``valid_at`` under current belief."""
        return " ".join([_queries.is_fact_pattern(self._fact_type, _checked(variable)),
                         _queries.holds_at_pattern(utc_instant(valid_at, "valid_at"), variable)])

    def holds_as_of(self, variable: str, valid_at: datetime, known_at: datetime) -> str:
        """``variable`` is a version of this fact type that held at ``valid_at``, as believed at ``known_at``."""
        return " ".join([_queries.is_fact_pattern(self._fact_type, _checked(variable)),
                         _queries.holds_as_of_pattern(utc_instant(valid_at, "valid_at"),
                                                     utc_instant(known_at, "known_at"), variable)])


class FragmentsDescriptor:
    """Makes ``SomeFact.tql`` the :class:`TypeQLFragments` for that fact type."""

    def __get__(self, instance: object, owner: type[Fact]) -> TypeQLFragments:
        return TypeQLFragments(owner)


def _checked(variable: str) -> str:
    if not isinstance(variable, str) or not _VARIABLE.fullmatch(variable):
        raise InvalidFactError(f"{variable!r} is not a TypeQL variable such as $e")
    return variable
