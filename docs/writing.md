# Writing facts

Every write changes what one timeline says over an interval of valid time. Writes go through a timeline's
handle, given the fact type and its identity:

```python
emp = fb.timeline(Employment, employee=alex)
```

A write closes the versions it changes, at the write's system time, and inserts their replacements. A
version whose content the write leaves as it is isn't touched, so a write that changes nothing records
nothing. Adjacent versions are never merged, even when they end up with equal content.

## The four writes

```python
emp.put(employer=acme, daily_rate=100.0, valid_from=jan1)    # the content over the interval becomes this
emp.patch(daily_rate=211.0, valid_from=feb15)                # change some fields of every version in it
emp.end(sep1)                                                # the fact stops holding at sep1
emp.retract(valid_from=mar1, valid_to=apr1)                  # the fact never held over [mar1, apr1)
```

- **`put(*, valid_from, valid_to=UNTIL_NEXT_CHANGE, **content)`** sets the fact's whole content over
  `[valid_from, valid_to)`. Every required field must be given; optional fields default to `None`, and
  sequences to `()`.
- **`patch(*, valid_from, valid_to=UNTIL_NEXT_CHANGE, on_gap="error", **delta)`** changes the given fields
  of every version that overlaps the interval, each relative to its own content: other fields keep whatever
  value each version had. Patching valid time that no version covers raises `GapError`, unless
  `on_gap="skip"`, which patches the covered parts and leaves the gaps empty.
- **`end(at)`** retracts the fact from `at` onwards. `at` is the first instant it no longer holds.
- **`retract(*, valid_from=None, valid_to=None)`** removes the fact from `[valid_from, valid_to)`. With no
  arguments it retracts the whole timeline, for example a fact recorded against the wrong person.
  `valid_to` can't be given without `valid_from`.

Identity fields can't be written: they name the timeline. Each write returns a `WriteResult`, with the
write's system time `at`, the number of versions it `superseded` (closed) and the number it `asserted`
(inserted). A write that changes nothing returns `superseded == asserted == 0`.

### Where an interval ends

`valid_to` defaults to `UNTIL_NEXT_CHANGE`: the change holds from `valid_from` until the next recorded
change. That's the end of the version that covers `valid_from`; if none does, the start of the next version;
if there's none, open-ended. So by default a correction doesn't overwrite later changes:

```python
emp.put(employer=acme, daily_rate=100.0, valid_from=jan1)      # [jan1, ∞)
emp.patch(daily_rate=250.0, valid_from=mar1)                   # [mar1, ∞)
emp.patch(daily_rate=211.0, valid_from=feb15)                  # [feb15, mar1): stops at the March change
emp.patch(daily_rate=211.0, valid_from=feb15, valid_to=None)   # [feb15, ∞): overrides the March change too
```

Pass `valid_to=None` for "from `valid_from` onwards, overriding everything later", or a datetime for an
explicit end.

### Clearing and editing fields

In a patch, `UNSET` (or `None`) clears an optional field, or empties a sequence. `Add(...)` and
`Remove(...)` change a sequence field's elements, relative to each version's own elements:

```python
emp.patch(manager=UNSET, valid_from=jun1)
emp.patch(skills=Add("rust", "go"), valid_from=jun1)
emp.patch(skills=Remove("cobol"), valid_from=jun1)
```

Adding an element a sequence already has, or removing one it doesn't, does nothing.

## Transactions

Each write through a `TimelineHandle` commits on its own. To make several writes with one system time and
one commit, use a transaction:

```python
with fb.transaction() as tx:
    kim = tx.insert(Person(person_id="P-1002", full_name="Kim Lee"))
    tx.timeline(Employment, employee=kim).put(employer=acme, daily_rate=300.0, valid_from=jan1)
    tx.timeline(Employment, employee=alex).end(sep1)
```

- The transaction's system time, `tx.system_time`, is fixed when the `with` block starts.
- Each write is planned when it's made, against the transaction's earlier writes to the same timeline, so
  several writes to one timeline compose. Only their net result is written, when the block ends without an
  exception. If the block raises, nothing is written.
- `tx.insert(entity)` and `tx.update(entity)` write entities straight away, inside the transaction, so later
  writes in it can refer to them. They work as [`fb.insert` and `fb.update`](fact-bases.md#entities) do.
- Reads through the fact base don't see the transaction's writes until it commits.
- `tx.raw` is the driver's transaction, for raw TypeQL that commits together with the library's writes.
  Raw queries run immediately, before the library's writes are made.

A transaction can only be used inside its `with` block.

## What a write checks

- Values are checked against the fact's fields: unknown fields, missing required fields and wrongly typed
  values raise `InvalidFactError`.
- Every entity a write refers to must be of a type in the model, or the write raises `ModelError`, and must
  exist, or it raises `EntityNotFoundError`.
- The clock must have moved on since the timeline's last write, or the write raises `ClockSkewError`.
- After writing, the timeline's current versions must not overlap in valid time, or the write is rolled
  back with `OverlapError`. A correct write can't cause this; it guards against corrupt data.
- If a concurrent transaction changed the same versions, the commit fails with `ConcurrentWriteError`.
  Re-run the write. Concurrent writes into the same *gap* in valid time aren't detected at write time;
  `fb.check()` finds any overlaps they leave.
