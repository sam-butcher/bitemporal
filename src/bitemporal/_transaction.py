"""Transactions: several writes that share one system time and one commit (design §4.5)."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack
from datetime import datetime
from types import TracebackType
from typing import Any, Generic, overload

from typedb.driver import Transaction as DriverTransaction
from typedb.driver import TransactionType

from . import _driver
from ._coercion import coerce_content, referenced_entities
from ._context import Context
from ._edits import UNSET
from ._entities import insert_entity, update_entity
from ._errors import InvalidFactError
from ._fields import Cardinality, FieldInfo
from ._interval import UNTIL_NEXT_CHANGE, UntilNextChange, ValidTo
from ._model import Model
from ._records import Content, Entity, Fact, FactT, Ref, TimelineKey
from ._results import WriteResult
from ._splice import Change, OnGap, Patch, Replace, Retract, values_written
from ._values import optional_utc_instant, utc_instant
from ._writing import TimelineChanges


class Transaction:
    """Writes that share one system time and one commit. Use it as a context manager::

        with fb.transaction() as tx:
            tx.timeline(Employment, employee=alex).patch(daily_rate=211.0, valid_from=feb15)
            tx.timeline(Employment, employee=sam).end(sep1)

    Each write is planned when it is made, against the transaction's earlier writes, and the net result
    is written when the block ends without an exception; otherwise nothing is. Reads through the fact
    base don't see the transaction's writes until then. Queries on :attr:`raw` run immediately, before
    the library's writes.
    """

    def __init__(self, context: Context):
        self._ctx = context
        self._exit_stack = ExitStack()
        self._driver_tx: DriverTransaction | None = None
        self._system_time: datetime | None = None
        self._changes: dict[TimelineKey[Any], TimelineChanges] = {}
        self._must_commit = False

    def __enter__(self) -> Transaction:
        self._driver_tx = self._exit_stack.enter_context(self._ctx.transaction(TransactionType.WRITE))
        self._system_time = self._ctx.now()
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None,
                 traceback: TracebackType | None) -> None:
        with self._exit_stack:
            if exc_type is None:
                self._commit()

    @property
    def system_time(self) -> datetime:
        """The system time of every write in the transaction, fixed when its with block starts."""
        if self._system_time is None:
            raise RuntimeError("use the transaction inside its with block")
        return self._system_time

    @property
    def raw(self) -> DriverTransaction:
        """The driver transaction, for raw TypeQL that should commit together with the library's writes."""
        self._must_commit = True
        return self._require_open()

    def insert(self, entity: Entity) -> Ref[Any]:
        """Insert a (non-temporal) entity, so the transaction's writes can refer to it. Returns a reference to
        it. Raises :class:`EntityExistsError` if an entity with its key exists."""
        self._ctx.model.check_entity(type(entity))
        ref = insert_entity(self._require_open(), entity)
        self._must_commit = True
        return ref

    def update(self, entity: Entity) -> Ref[Any]:
        """Overwrite the entity with ``entity``'s key with ``entity``'s values: entities aren't temporal, so
        the old values are gone. Attributes its type doesn't declare are kept. Returns a reference to it.
        Raises :class:`EntityNotFoundError` if there's no such entity."""
        self._ctx.model.check_entity(type(entity))
        ref = update_entity(self._require_open(), entity)
        self._must_commit = True
        return ref

    @overload
    def timeline(self, fact_type: type[FactT], **identity: Any) -> TimelineWriter[FactT]: ...
    @overload
    def timeline(self, fact_type: str, **identity: Any) -> TimelineWriter[Fact]: ...
    def timeline(self, fact_type: type[Fact] | str, **identity: Any) -> TimelineWriter[Any]:
        """The writes to one fact's timeline, given its identity: ``employee=alex``."""
        timeline = self._ctx.timeline_key(fact_type, identity)
        return TimelineWriter(timeline, self._ctx.model, lambda: self._changes_to(timeline))

    def _changes_to(self, timeline: TimelineKey[Any]) -> TimelineChanges:
        """The timeline's changes so far. Its current versions are read when it's first written."""
        if timeline not in self._changes:
            self._changes[timeline] = TimelineChanges.start(
                self._require_open(), self._ctx.model, timeline, self.system_time)
        return self._changes[timeline]

    def _commit(self) -> None:
        tx = self._require_open()
        wrote = [changes.flush() for changes in self._changes.values()]
        if any(wrote) or self._must_commit:
            _driver.commit(tx)

    def _require_open(self) -> DriverTransaction:
        if self._driver_tx is None or not self._driver_tx.is_open():
            raise RuntimeError("use the transaction inside its with block")
        return self._driver_tx


class TimelineWriter(Generic[FactT]):
    """The writes to one fact's timeline within a :class:`Transaction`."""

    def __init__(self, timeline: TimelineKey[FactT], model: Model, changes: Callable[[], TimelineChanges]):
        self._timeline = timeline
        self._model = model
        self._changes = changes

    @property
    def fact_type(self) -> type[FactT]:
        return self._timeline.fact_type

    @property
    def identity(self) -> dict[str, Any]:
        return dict(self._timeline.identity)

    def __repr__(self) -> str:
        return f"TimelineWriter({self._timeline!r})"

    def put(self, *, valid_from: datetime, valid_to: ValidTo = UNTIL_NEXT_CHANGE,
            **content: Any) -> WriteResult:
        """Replace: over ``[valid_from, valid_to)`` the fact's content becomes ``content``.

        ``valid_to`` defaults to ``UNTIL_NEXT_CHANGE``: the end of the version covering ``valid_from``.
        Pass ``valid_to=None`` to mean "from ``valid_from`` onwards, overriding everything later".
        """
        values = coerce_content(self.fact_type, content, partial=False)
        return self._apply(Replace(values), valid_from, valid_to)

    def patch(self, *, valid_from: datetime, valid_to: ValidTo = UNTIL_NEXT_CHANGE,
              on_gap: OnGap = "error", **delta: Any) -> WriteResult:
        """Patch: every version overlapping ``[valid_from, valid_to)`` gets ``delta`` applied.

        Pass ``UNSET`` (or ``None``) to clear an optional field, or a sequence field. Patching valid time
        that no version covers raises :class:`GapError`, unless ``on_gap="skip"``.
        """
        if not delta:
            raise InvalidFactError("patch needs at least one field to change")
        values = coerce_content(self.fact_type, self._resolve_clears(delta), partial=True)
        return self._apply(Patch(values, on_gap), valid_from, valid_to)

    def end(self, at: datetime) -> WriteResult:
        """End the fact at ``at``: retract it over ``[at, ∞)``. ``at`` is the first instant it no longer holds."""
        return self.retract(valid_from=at, valid_to=None)

    def retract(self, *, valid_from: datetime | None = None, valid_to: datetime | None = None) -> WriteResult:
        """Retract: the timeline says nothing over ``[valid_from, valid_to)``.

        With no arguments, retract everything (e.g. a fact recorded against the wrong subject).
        ``valid_to`` can't be given without ``valid_from``.
        """
        if valid_from is None and valid_to is not None:
            raise InvalidFactError("valid_to needs a valid_from; with neither, the whole timeline is retracted")
        return self._apply(Retract(), valid_from, valid_to)

    def _resolve_clears(self, delta: Content) -> dict[str, Any]:
        """Replace ``UNSET`` and ``None`` with the field's empty value: None, or an empty sequence."""
        fields = self.fact_type.content_fields()
        return {name: _empty_value(fields[name]) if name in fields and (value is UNSET or value is None) else value
                for name, value in delta.items()}

    def _apply(self, change: Change, valid_from: datetime | None,
               valid_to: ValidTo) -> WriteResult:
        """Plan ``change``. It is written when the transaction commits."""
        for ref in referenced_entities(self.fact_type, values_written(change)):
            self._model.check_entity(ref.type)
        start = optional_utc_instant(valid_from, "valid_from")
        return self._changes().apply(change, start, _valid_to_instant(valid_to))


def _valid_to_instant(valid_to: ValidTo) -> ValidTo:
    if valid_to is None or isinstance(valid_to, UntilNextChange):
        return valid_to
    return utc_instant(valid_to, "valid_to")


def _empty_value(fact_field: FieldInfo) -> Any:
    return () if fact_field.cardinality is Cardinality.MANY else None
