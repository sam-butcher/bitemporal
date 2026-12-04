# Reading facts

Every read answers a question about two times: **`valid_at`**, when something was true, and
**`known_at`**, when it was believed. `known_at` defaults to now: what the database believes today.

## One timeline

```python
emp = fb.timeline(Employment, employee=alex)

emp.get(valid_at=mar20)                         # the version that holds at mar20, as believed now
emp.get(valid_at=mar20, known_at=mar20_noon)    # ...as it was believed at noon on mar20
emp.history()                                   # the timeline as believed now: a Timeline
emp.history(known_at=mar20_noon)                # ...as it was believed then
emp.audit()                                     # every version ever recorded, superseded ones included
emp.believed_since(valid_at=mar20)              # when what we now believe about mar20 was first recorded
```

- **`get(*, valid_at, known_at=None)`** returns the `Version` that holds at `valid_at`, or `None` if the
  fact didn't hold then. `fb.get(Employment, employee=alex, valid_at=...)` is shorthand for it.
- **`history(*, known_at=None)`** returns a [`Timeline`](#timeline): the versions believed at `known_at`, in
  valid-time order.
- **`audit()`** returns every version ever recorded, in order of system time and then valid time. This is
  the full bitemporal record, the "six-row table".
- **`believed_since(*, valid_at, known_at=None)`** returns when the belief held at `known_at` about
  `valid_at` was first recorded, and believed without a break since; `None` if the fact didn't hold. This can
  be earlier than the holding version's own system start: a write re-records the unchanged parts of the
  versions it splits, so the version holding a belief may be newer than the belief.

`emp.fact_type` and `emp.identity` give the timeline's fact type and identity.

## Results

### Version

A `Version` is one version of a fact:

- `fact`: the fact, such as `Employment(employee=Person.ref("P-1001"), employer=Company.ref("Acme"), daily_rate=211.0)`.
  Field access is forwarded to it, so `version.daily_rate` works.
- `valid`: the `Interval` of valid time over which it holds.
- `system`: the `Interval` of system time over which it was believed. `is_current` is `True` while it
  still is, meaning `system.end` is `None`.
- `iid`: its TypeDB IID, for [raw queries](escape-hatches.md).

Role players come back as `Ref`s. `fb.load(ref)` reads the entity.

### Interval

An `Interval(start, end=None)` is a half-open span `[start, end)`; an `end` of `None` means open-ended. An
interval always has a start, and its end, if any, is after its start. `interval.contains(t)` and
`interval.overlaps(other)` test it.

### Timeline

A `Timeline` is a timeline's versions as believed at one system time, in valid-time order. It's a sequence of
`Version`s, so it can be indexed, sliced and iterated, and it has:

- **`at(instant)`**: the version that holds at `instant`, or `None`.
- **`coalesced()`**: one `Period` for each stretch of valid time over which the fact held without changing.
  Adjacent versions with equal content are merged, since the library never merges them when it stores them.
  A `Period` has the `fact` and its `valid` interval, and forwards field access like a `Version`.
- **`gaps(within=None)`**: the intervals within `within` in which the fact didn't hold. Without `within`,
  the gaps between the first version's start and the last version's end.
- **`to_rows()`**: one dict per version: each field's value, then `valid_from`, `valid_to`, `system_from`
  and `system_to`.
- **`to_pandas()`**: `to_rows()` as a pandas DataFrame, with UTC timestamps and `NaT` for open ends. It
  needs pandas: `pip install 'bitemporal[pandas]'`.

```python
cover = fb.timeline(Cover, consumer=jay).history()
cover.gaps(within=Interval(utc(2112, 1, 1), utc(2113, 1, 1)))   # when Jay wasn't covered in 2112
[p for p in cover.coalesced() if p.cover_type == "Full"]        # Full cover, policy years merged
```

## Across timelines

```python
fb.find(Employment, employer=acme, valid_at=mar25)
fb.find(Employment, employer=acme, valid_during=Interval(jan1, apr1), known_at=apr1)
fb.facts_about(alex, known_at=mar25_noon)
fb.timelines(Employment)
fb.diff(Employment, valid_at=mar25, known_at=(mar25_noon, None))
fb.changes(system_at=mar15)
fb.revisions(since=mar1, until=apr1)
```

Results come back in a stable order: by timeline, then by valid time.

### find

**`find(fact_type, *, valid_at=None, valid_during=None, known_at=None, where=None, match=None, **filters)`**
returns the versions of `fact_type`, as believed at `known_at`, that pass every filter. Give exactly one of:

- `valid_at`: the versions that hold at that instant, at most one per timeline.
- `valid_during=Interval(a, b)`: every version whose valid time overlaps `[a, b)`, so a timeline can return
  several.

Three kinds of filter can be combined:

- **`**filters`** match a field's value: `employer=acme` for a role (identifying roles included), with an
  entity or a `Ref`; `daily_rate=100.0` for an attribute; and one element, such as `skills="rust"`, for a
  sequence field, which matches when the sequence contains it.
- **`where=`** compares attributes, using `F`: `where=F.daily_rate > 200`. Combine comparisons with `&`,
  each in its own parentheses: `where=(F.daily_rate > 200) & (F.daily_rate < 300)`. The operators are `==`, `!=`,
  `<`, `<=`, `>` and `>=`. On a sequence field, a comparison holds if any element does. Roles can't be
  compared; filter on them with `**filters`.
- **`match=`** is a raw TypeQL pattern, in which `$f` is the fact:
  `match='$f links (employer: $c); $c has name "Acme";'`. Its other variables can't clash with the
  library's.

### snapshot

`fb.snapshot(*, valid_at, known_at=None)` fixes one point on both axes for every read through it.
`known_at` defaults to the clock's time when the snapshot is made, so later writes never change what it
reads.

```python
snap = fb.snapshot(valid_at=mar20, known_at=mar25_noon)
snap.get(Employment, employee=alex)
snap.find(Employment, employer=acme, where=F.daily_rate > 200)
snap.facts_about(alex)
```

### facts_about

**`facts_about(entity, *, known_at=None)`** returns every version, believed at `known_at`, of every fact in
the model that the entity plays a role in. On a snapshot, only those that hold at its `valid_at`.

### timelines

**`timelines(fact_type)`** returns a handle on every timeline of `fact_type` that has ever had a version,
retracted ones included, sorted by identity.

### diff

**`diff(fact_type, *, valid_at, known_at=(then, now))`** compares two beliefs about one valid time. For each
timeline whose fact at `valid_at` was believed differently at `then` and at `now` (`None` meaning now), it
returns the pair `(then_version, now_version)`. Either may be `None`, where that belief held nothing. It
answers reconciliation questions, such as "was anyone paid at a rate that was later corrected?".

```python
for then, now in fb.diff(Employment, valid_at=payday, known_at=(payroll_run, None)):
    print(then.daily_rate if then else None, "->", now.daily_rate if now else None)
```

### changes and revisions

Each write records its versions at one system time. A `Revision` is everything recorded at one system time:
its time `at`, the versions it `superseded`, and the versions it `asserted`.

- **`changes(*, system_at)`** returns the `Revision` at exactly `system_at`. A write's `WriteResult.at` is
  its system time.
- **`revisions(*, since=None, until=None)`** returns a `Revision` for each system time in `[since, until)`
  at which anything was recorded, in time order: an audit log. Leave out a bound for no bound.

Both cover the model's fact types.

## Fact types by name

Everywhere a fact class is accepted, its TypeQL label is too: `fb.find("employment", valid_at=...)`. See
[types from an existing schema](modelling.md#types-from-an-existing-schema).
