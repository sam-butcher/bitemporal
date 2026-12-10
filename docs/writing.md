# Writing facts

Every write changes what one timeline says over an interval of valid time. You write through a timeline's
handle, which you get from its fact type and identity:

```python
emp = fb.timeline(Employment, employee=alex)
```

Here `alex` is a person, or a [reference](modelling.md#referring-to-entities) to one, such as
`Person.ref("P-1001")`.

A write closes the versions it changes, at its system time, and inserts their replacements. Versions whose
content it doesn't change are left alone, so a write that changes nothing records nothing. Adjacent versions
are never merged, even if their content ends up equal.

## The four writes

```python
emp.put(employer=acme, daily_rate=100.0, valid_from=jan1)    # set the whole content
emp.patch(daily_rate=211.0, valid_from=feb15)                # change some fields
emp.end(sep1)                                                # the fact stops holding at sep1
emp.retract(valid_from=mar1, valid_to=apr1)                  # the fact never held over [mar1, apr1)
```

- **`put(*, valid_from, valid_to=UNTIL_NEXT_CHANGE, **content)`** sets the fact's whole content over
  `[valid_from, valid_to)`. Required fields must be given; optional fields default to `None`, and sequences
  to `()`.
- **`patch(*, valid_from, valid_to=UNTIL_NEXT_CHANGE, on_gap="error", **delta)`** changes the given fields of
  every version in the interval, and leaves each version's other fields as they were. If part of the
  interval has no version, it raises `GapError`. With `on_gap="skip"`, it patches the parts that have
  versions, and leaves the gaps empty.
- **`end(at)`** retracts the fact from `at` onwards: `at` is the first instant it no longer holds.
- **`retract(*, valid_from=None, valid_to=None)`** removes the fact over `[valid_from, valid_to)`. With no
  arguments, it retracts the whole timeline, for a fact recorded against the wrong entity. `valid_to`
  requires `valid_from`.

Identity fields can't be written, since they name the timeline. Each write returns a `WriteResult`: the
write's system time, `at`, and the number of versions it `superseded` (closed) and `asserted` (inserted).
Both counts are 0 if the write changed nothing.

### Where an interval ends

`valid_to` defaults to `UNTIL_NEXT_CHANGE`, which ends the interval at the next recorded change. That's the
end of the version covering `valid_from`; if there is none, the start of the next version; if there is none,
the interval is open-ended. So by default a correction doesn't overwrite later changes:

```python
emp.put(employer=acme, daily_rate=100.0, valid_from=jan1)      # [jan1, ∞)
emp.patch(daily_rate=250.0, valid_from=mar1)                   # [mar1, ∞)
emp.patch(daily_rate=211.0, valid_from=feb15)                  # [feb15, mar1): stops at the March change
emp.patch(daily_rate=211.0, valid_from=feb15, valid_to=None)   # [feb15, ∞): overrides the March change too
```

Pass `valid_to=None` to apply a change from `valid_from` onwards, overriding later changes, or a datetime
for an explicit end.

### Clearing and editing fields

In a patch, `UNSET` or `None` clears an optional field or empties a sequence. `Add(...)` and `Remove(...)`
add and remove elements of a sequence field, in each version's own sequence:

```python
emp.patch(manager=UNSET, valid_from=jun1)
emp.patch(skills=Add("rust", "go"), valid_from=jun1)
emp.patch(skills=Remove("cobol"), valid_from=jun1)
```

Adding an element that's already there, or removing one that isn't, has no effect.

## Transactions

Each write through a `TimelineHandle` commits on its own. A transaction makes several writes with one
system time and one commit:

```python
with fb.transaction() as tx:
    kim = tx.insert(Person(person_id="P-1002", full_name="Kim Lee"))
    tx.timeline(Employment, employee=kim).put(employer=acme, daily_rate=300.0, valid_from=jan1)
    tx.timeline(Employment, employee=alex).end(sep1)
```

- `tx.system_time` is fixed when the `with` block starts.
- Writes to the same timeline build on each other. Their net result is written when the block exits
  normally. If the block raises, nothing is written.
- `tx.insert(entity)` and `tx.update(entity)` write immediately, inside the transaction, so later writes can
  refer to the entity. They behave like [`fb.insert` and `fb.update`](fact-bases.md#entities).
- Reads through the fact base don't see the transaction's writes until it commits.
- `tx.raw` is the driver's transaction. Queries on it run immediately, before the library's writes, and
  commit with them.

Using a transaction outside its `with` block raises `RuntimeError`.

## What a write checks

- Values must match the fact's fields. Unknown fields, missing required fields and wrongly typed values
  raise `InvalidFactError`.
- Every entity a write refers to must have a type in the model, or the write raises `ModelError`, and must
  exist, or it raises `EntityNotFoundError`.
- The clock must have moved on since the timeline's last write, or the write raises `ClockSkewError`.
- The timeline's current versions must not overlap in valid time after the write, or the write is rolled
  back with `OverlapError`. Correct writes can't cause this; it catches data that is already corrupt.
- If a concurrent transaction wrote to the same timeline, the commit raises `ConcurrentWriteError`, and
  the write can be retried. Every write updates its timeline's lock, a `timeline-lock` entity, so two
  writes to one timeline conflict even when they change different parts of its valid time.
