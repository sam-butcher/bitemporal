"""Enforced bitemporal facts on TypeDB, without writing TypeQL."""

import inspect as _inspect
from types import FunctionType as _FunctionType

from . import tql
from ._checks import Invariant, Violation
from ._clock import Clock, FixedClock, SystemClock
from ._edits import UNSET, Add, Remove
from ._errors import (
                     BitemporalError,
                     ClockSkewError,
                     ConcurrentWriteError,
                     DestructiveChangeError,
                     EntityExistsError,
                     EntityNotFoundError,
                     GapError,
                     InvalidFactError,
                     ModelError,
                     OverlapError,
                     SchemaMismatchError,
)
from ._fact_base import FactBase, Snapshot, open_driver
from ._fields import Field
from ._filters import F
from ._interval import UNTIL_NEXT_CHANGE, Interval, UntilNextChange
from ._model import Model
from ._records import Entity, Fact, FactId, Key, Ref, Role, Subject
from ._results import Period, Revision, Version, WriteResult
from ._schema.migration import SchemaChange
from ._timeline import Timeline, TimelineHandle
from ._transaction import TimelineWriter, Transaction

__all__ = [
    "FactBase", "open_driver", "Snapshot", "Model",
    "Entity", "Fact", "Key", "Subject", "Role", "FactId", "Field", "Ref",
    "TimelineHandle", "Timeline", "Transaction", "TimelineWriter", "UNTIL_NEXT_CHANGE", "UntilNextChange", "UNSET",
    "Add", "Remove",
    "Version", "Period", "WriteResult", "Revision", "Interval", "F", "tql", "Violation", "Invariant", "SchemaChange",
    "Clock", "SystemClock", "FixedClock",
    "BitemporalError", "ModelError", "InvalidFactError", "EntityNotFoundError", "EntityExistsError", "GapError",
    "OverlapError", "ClockSkewError", "ConcurrentWriteError", "SchemaMismatchError", "DestructiveChangeError",
]


def _name_from_here(public: type | _FunctionType) -> None:
    """Name ``public`` by this module, so tracebacks, reprs and ``help()`` read ``bitemporal.OverlapError``
    rather than a private path. A class's annotations are resolved first, in the module that defines them:
    they're strings, and ``typing.get_type_hints`` resolves a class's strings in the module that
    ``__module__`` names. A function's are resolved in its ``__globals__``, so they need nothing."""
    if isinstance(public, type):
        public.__annotations__ = _inspect.get_annotations(public, eval_str=True)
    public.__module__ = __name__


for _name in __all__:
    if isinstance(globals()[_name], (type, _FunctionType)):
        _name_from_here(globals()[_name])
del _name
