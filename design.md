# Bitemporal library for TypeDB: design proposal

Status: draft for discussion.

## 1. Goals

1. Users model and query bitemporal facts **without writing TypeQL**.
2. Bitemporality is **persistent and enforced**: the rules live in the TypeDB schema and in one write path, not in each developer's memory.
3. **Escape hatches** to TypeQL at every level: raw queries, reusable fragments, and a schema that plain TypeQL users can still read and query.
4. A small surface, roughly `fact_base.get("employments", from=person_1, at=time)`.

Out of scope for v1: making entities themselves bitemporal (model those values as facts, as the salary example does; see §3), live migration of existing non-temporal schema, and performance tuning (§9).

## 2. The model in one paragraph

The library uses the schema from blog post 2 unchanged. A later phase adds one keyed `timeline-anchor` entity for concurrency control (§4.4). There is an abstract `bitemporal-fact` relation with four timestamps 
(`valid-from`, `valid-to`, `system-from`, `system-to`) and a `subject` role. 
A concrete fact type subtypes it. Roles that **identify** the fact specialise `subject`. 
The other roles and the attributes are **versioned content**. 
All the versions of a fact that share the same identity (the same subjects, or the same `FactId`) make up one **timeline**. 
Versions are never deleted. A write closes versions in system time and inserts new ones. 
Intervals are half-open, `[from, to)`. A missing `-to` means "open". An `Interval` is always a span that could be stored on a version: it has a start, and its end, if any, is after its start.
Every time passed to the library must be a timezone-aware `datetime`. Naive datetimes and bare `date`s are rejected. All four timestamps are stored as `datetime-tz`.

Because we keep that schema, any database the library manages can still be queried with the TypeQL from the blog posts.

## 3. Defining a model

Facts and entities are declared as Python classes. The library generates the TypeQL `define` from them.

```python
from datetime import datetime
from bitemporal import Entity, Fact, Key, Subject, Role

class Person(Entity):
    person_id: Key[str]
    full_name: str

class Company(Entity):
    name: Key[str]

class Employment(Fact):
    employee: Subject[Person]          # identifies the timeline
    employer: Role[Company]            # versioned content
    daily_rate: float                  # versioned content
```

Mapping rules:

| Python                                                             | TypeQL                                                                                                              |
|:-------------------------------------------------------------------|:--------------------------------------------------------------------------------------------------------------------|
| class name `Employment`, field `daily_rate`                        | `employment`, `daily-rate` (kebab-case; overridable with `class Employment(Fact, label=...)` and `Field(name=...)`) |
| `str` / `int` / `float` / `bool` / `Decimal` / `date` / `datetime` | `string` / `integer` / `double` / `boolean` / `decimal` / `date` / `datetime-tz`                                    |
| `T`                                                                | `@card(1..1)`                                                                                                       |
| `T \| None`                                                        | `@card(0..1)`                                                                                                       |
| `Sequence[T]` (distinct elements, kept sorted)                     | `@card(0..)`                                                                                                        |
| `Key[T]` (entities only)                                           | `@key`                                                                                                              |
| `Subject[E]`                                                       | `relates <role> as subject @card(1..1)`, and `E plays <fact>:<role>`                                                |
| `Role[E]`, `Role[E] \| None`, `Sequence[Role[E]]`                  | an ordinary `relates` with the matching card                                                                        |
| `Role[A \| B \| C]` (a union of entity types; also `Subject[...]`) | one `relates <role>`, and a separate `plays <fact>:<role>` on each of `A`, `B` and `C`                              |
| `class B(A)`, where `A` is an `Entity`                             | `entity b sub a`; `abstract=True` on `A` adds `@abstract`                                                           |
| `Role[A]` (also `Subject[A]`), where `A` has subclasses            | `A plays <fact>:<role>` only; every subtype inherits it                                                             |
| `FactId[T]`                                                        | an identity attribute with no `@key`, for facts that no combination of role players identifies (see the note below) |

Generated schema for the example, which is exactly blog post 2:

```typeql
define
  attribute valid-from, value datetime-tz;  # ... and the other three timestamps
  attribute fact-id @abstract;              # each FactId attribute subtypes this
  relation bitemporal-fact @abstract,
    relates subject @card(0..),             # FactId facts have no subjects
    owns valid-from @card(1..1), owns valid-to @card(0..1),
    owns system-from @card(1..1), owns system-to @card(0..1);

  relation employment sub bitemporal-fact,
    relates employee as subject @card(1..1),
    relates employer @card(1..1),
    owns daily-rate @card(1..1);
  entity person, owns person-id @key, owns full-name @card(1..1), plays employment:employee;
  ...
  fun holds-as-of(...) -> boolean: ...   # generic, written once against bitemporal-fact
  fun holds-at(...) -> boolean: ...
  fun overlapping-current-facts() -> { bitemporal-fact, bitemporal-fact }: ...  # generated: see below
```

Model-definition validation, done when the class is created:
- A fact has at least one `Subject`, or exactly one `FactId` and no `Subject`. A `FactId` fact also needs a required `Role`, because TypeDB doesn't keep a relation with no role players.
- Field names must not collide with the reserved names `valid_from`, `valid_to`, `system_from`, `system_to`, `valid_at`, `known_at` and `on_gap`, which keeps keyword arguments unambiguous (§5), or with any attribute or method that every entity or fact has, such as `typeql_label`, `tql`, `fields()` or `content()`, which a field would hide.
- Every entity that a fact refers to has a `Key`. The library needs a stable handle to address an entity from Python.

**`FactId` and `@key`.** As `notes.md` points out, a fact's identity names a *set* of versions, so it can't be `@key`. `FactId` attributes are therefore plain attributes that every version of the timeline copies. Each one subtypes the abstract `fact-id`, so the generic overlap function can match a timeline's versions by id without knowing the fact type, and a `FactId` label can't also be an ordinary attribute anywhere in the model. Until anchors land, the library enforces "one timeline per id" through the overlap check. After that, the `@key` lives on the timeline's anchor (§4.4).

**The overlap function is generated.** `overlapping-current-facts` treats two versions as one timeline when they have the same subjects or the same `fact-id`. TypeDB rejects a function with a branch that no type in the schema can match, so the function includes only the branches that the database's fact types use. These come from the database's types, not the model's, because the function covers every fact type in the database, including those of other models sharing it. A database with no fact types has no overlap function, since neither branch would type-check, and `fb.check()` then has nothing to check. `migrate()` redefines the function when its branches change.

**Only what's declared bitemporal is bitemporal.** **Decision:** entity attributes such as `Person.full_name` are ordinary TypeDB attributes. They are overwritten in place and have no history. A value only gets valid time and system time if it is declared as part of a `Fact`, in the way that post 1 turns a salary into a fact. The `Temporal[...]` sugar planned for Later (§8) is still an explicit opt-in. It generates that fact type for you.

**The model.** A fact base manages one `Model`: the set of entity and fact types its schema is generated from. `Model([Employment, Charity])` includes the players of each fact's roles and the supertypes of each entity automatically. Subtypes are not discovered, so a subtype must be listed or referenced by a fact. Building the model checks that no two types share a TypeQL label, that no type uses a reserved label, and that each attribute label has one value type across the whole model, because TypeQL attribute types are global. Anywhere a model is accepted, a plain list of classes is too.

**Instances are immutable.** Entity and fact instances can't be changed after creation: a fact changes by writing a new version, and an entity by passing a new instance with the same key to `fb.update()`, which overwrites the stored one. `fb.insert()` of an entity whose key exists raises `EntityExistsError`, and `fb.update()` of one that doesn't raises `EntityNotFoundError`. An update changes only the attributes the class declares.

**Adopting an existing schema.** `Fact.from_schema(fact_base, "employment")` introspects a type that already exists, checks that it meets the constraints above (it subtypes `bitemporal-fact`, is identified by subjects or a `FactId`, and has the timestamps), and builds the Python class at runtime, along with classes for any entity types its roles need that the model lacks. Annotations such as `@card` and `@key` can't be queried, so it reads the database's exported schema. Only the shapes the library itself defines are accepted; anything else raises `SchemaMismatchError`. Built classes join the fact base's model, so each is built once. The string API (§5.4) uses this.

`fb.migrate()` diffs the model's types, and the library's own types and functions, against the live schema: types clause by clause, functions by their text. Types and functions the model doesn't declare are never touched, so other applications can share the database. For the same reason, an entity type's `plays` for a relation the model doesn't declare is left alone: the role belongs to that relation's model.
- **Additive changes** are applied: new types, new `owns`, `relates` and `plays`, a looser `@card`, and removing `@abstract`. None of these can invalidate existing data.
- **Destructive changes** are anything else: a removal, a tighter or different annotation, a new supertype or value type, or making a type abstract. If there are any, `DestructiveChangeError` lists them all and nothing changes. `allow_destructive=True` applies them, and TypeDB still refuses one that existing data violates.
- A change the library never makes itself raises `SchemaMismatchError`, to be made by hand. Examples are turning an entity type into a relation type, turning a role into a subject or back, and removing an attribute's value type.

All the changes are made in one schema transaction. TypeDB checks the schema, functions included, only at commit, so a change to the types and the function that depends on them succeed or fail together. It returns the changes it made, as `SchemaChange`s, and `migrate(dry_run=True)` returns them without making them.

## 4. Writing

### 4.1 One primitive: splice

Every write in the blog posts and in `notes.md` is a case of one operation:

> Over the valid interval `W = [a, b)`, as of system time `T`, change what the timeline says.

The change is one of:
- **Replace(C)**: the content over `W` becomes `C`.
- **Patch(Δ)**: every version overlapping `W` has `Δ` applied to it. Other fields keep whatever value each version had.
- **Retract**: the timeline says nothing over `W`.

Algorithm (pure Python, no I/O):

```
V = current versions of the timeline (no system-to) whose valid interval overlaps W, sorted
U = []                                                   # versions the change leaves as they are
for v in V:
    if not Retract and new(v) == v.content:              # new(v) is Δ(v.content) for Patch, C for Replace
        U += v.valid;  continue
    close v at T                                         # system-to = T
    if v.from < a:  insert (v.content, [v.from, a))      # left remnant
    if v.to   > b:  insert (v.content, [b, v.to))        # right remnant
    if Patch:       insert (Δ(v.content), [max(v.from,a), min(v.to,b)))
if Replace:
    for each maximal piece P of W not covered by U:
        insert (C, P)
every insert gets system-from = T
```

Checking this against the worked examples:

| Event                                                  | Call                                                   | Result                                                                                |
|:-------------------------------------------------------|:-------------------------------------------------------|:--------------------------------------------------------------------------------------|
| Rate corrected to 211 from 15 Feb (post 2, event 2)    | Patch `{daily_rate: 211}` from 15 Feb                  | Closes v1. Re-asserts Acme/100 for `[1 Jan, 15 Feb)` and inserts Acme/211 from 15 Feb |
| Moved to Globex at 250 from 1 Mar (event 4)            | Patch `{employer: globex, daily_rate: 250}` from 1 Mar | Left remnant Acme/211 for `[15 Feb, 1 Mar)`, then Globex/250                          |
| Resigns, last day 31 Aug (event 5)                     | Retract over `[1 Sep, ∞)`                              | Left remnant Globex/250 for `[1 Mar, 1 Sep)`                                          |
| `notes.md` "advanced case": 150 for `[20 Apr, 20 May)` | Patch `{amount: 150}` over that interval               | 100 / 150 / 200, with the 200 version left alone                                      |
| Entered against the wrong person                       | Retract over all of the timeline's valid time          | All current versions closed, nothing inserted                                         |

This produces exactly the six-row tables in both blog posts.

**Where an interval ends when no `valid_to` is given.** The blog pipelines let the new version inherit the old version's `valid-to`. In other words, "from `a` until the next recorded change". **Decision:** this is the default, `valid_to=UNTIL_NEXT_CHANGE`, and the API docs must say so prominently. The end `b` is resolved to the end of the version covering `a`. If no version covers `a`, it is the start of the next version, or open. It is resolved from the current versions before the write is planned (§4.2), so the planner only ever sees a concrete `W`. In the same way, a retraction with no arguments starts at the earliest current version, and a timeline with no versions has nothing to retract. `valid_to` can't be given without `valid_from`. To mean "from `a` onwards, overriding everything later", pass `valid_to=None` explicitly.

**No coalescing.** **Decision:** adjacent versions are never merged, even when a write leaves them with identical content. A write only touches the versions that overlap its interval, and every boundary that was recorded is kept.

**Unchanged versions are left alone.** A write records a new belief only where the belief actually changes. A version that a `Patch` or `Replace` would leave with the same content is not closed and re-inserted. A `Replace` inserts its content only over the parts of `W` not already holding it, so an identical `put` writes nothing.

**Patch deltas.** A delta is a mapping from field to new value. For optional and multi-valued fields there are operators, which cover the add, remove and replace cases listed in `notes.md`:

```python
{"daily_rate": 211.0}                    # set
{"manager": UNSET}                       # clear an optional field (None works too)
{"skills": Add("rust"), "tags": Remove("temp")}
```

Patching a gap is an error by default, because there is nothing to patch. What to do with gaps is part of the patch: `Patch(Δ, on_gap="error" | "skip")`, written `emp.patch(..., on_gap="skip")` in the API.

### 4.2 How a splice executes

Each public write runs in a single TypeDB write transaction:

1. **Read.** One concept-row query returns all of the timeline's current versions, not only those overlapping the write: step 2 needs the versions around `a` to resolve `W`. It returns them with their IIDs and the attributes and role players the model declares. **Decision:** the library assumes each fact type's schema matches its Python class, so a version has no content the class doesn't declare. Anything else on a version is not carried into the versions that replace it.
2. **Resolve.** The write's `valid_from` and `valid_to` are turned into a concrete `W = [a, b)` from the versions just read: `UNTIL_NEXT_CHANGE` and the start of a retraction with no arguments are resolved as in §4.1. This is a pure function, tested on its own.
3. **Plan.** `plan_splice(versions, change, W) -> WritePlan` is a pure function. The plan lists versions to close and versions to insert, without system times; step 4 stamps them all with the transaction's single `T` (§4.3). It is unit-tested without a database, including property-based tests (Hypothesis): no overlaps, coverage outside `W` is preserved, and every closed version keeps its valid time.
4. **Write.** The plan is rendered to TypeQL. Old versions are addressed by `iid` and role players by their key, so the queries are flat `update` and `insert` statements. The `try {}` gymnastics from the blog posts aren't needed, because the optional values were already resolved in Python.
5. **Verify.** A version of `overlapping-current-facts()` limited to this timeline must return nothing. Otherwise the transaction is rolled back with `OverlapError`.
6. **Commit.** An isolation conflict is raised as `ConcurrentWriteError` (§4.4). A write whose plan is empty commits nothing.

### 4.3 System time

- The library sets system time. Users never pass `system_from`. All closes and opens in one transaction share a single `T`. This is what makes the audit query "what changed in the 15 March correction?" work.
- `T` comes from an injectable `Clock`. The default is UTC wall time. Tests and backfills supply their own.
- **Monotonicity guard:** if `T` is earlier than or equal to the latest `system-from` or `system-to` already on the timeline, the write fails with `ClockSkewError`. Without the guard, a skewed client could rewrite history out of order.

### 4.4 Concurrent writers: timeline anchors (deferred)

**Decision:** every write creates or bumps a per-timeline **anchor**, so that TypeDB detects concurrent writes to the same timeline and aborts one of them.

**Status:** implementation is deferred: it is listed under Later in §8. Nothing else in the design depends on it. It adds one schema type and one statement per write. Until it lands:
- Races between writes that close the same version still fail at commit. TypeDB reports an isolation conflict, which the library raises as `ConcurrentWriteError` without retrying.
- Concurrent writes into the same **gap** in valid time can leave overlapping current versions, and nothing detects this at write time. `fb.check()` (§6) finds them after the fact. The PoC is meant for a single writer per timeline.

**Why it's needed.** The overlap check in §4.2 only sees its own transaction's snapshot. Two transactions that splice the same timeline concurrently can each pass the check and still leave overlapping versions between them. TypeDB's isolation catches some of these races, but not all. We tested this on TypeDB 3.13.6 with Python driver 3.13.6 (`spikes/q1_concurrency.py`). Two write transactions were opened on the same snapshot and their writes interleaved. A committed first, then B:

| Scenario                                                         | B's commit                  | Outcome                          |
|:-----------------------------------------------------------------|:----------------------------|:---------------------------------|
| Both splices close the same current version                      | `[STC2] isolation conflict` | consistent                       |
| Empty timeline, both insert into the gap                         | **succeeds**                | **overlapping current versions** |
| Same version, both also bump the anchor's `revision`             | `[STC2]`                    | consistent                       |
| Gap insert, both also bump the anchor                            | `[STC2]`                    | consistent                       |
| New timeline, both create the anchor (same `@key`)               | `[STC2]`                    | consistent                       |

TypeDB catches writes that both close the same version. It does not catch writes whose overlap falls in a gap, because neither transaction modifies anything the other one touches. That isn't an edge case. Any `Replace` into empty valid time does it, including the first `put` on a timeline or re-hiring someone after a break. So the conflict has to be forced, and that's what the anchor does.

**Schema.**

```typeql
define
  attribute anchor-id, value string;
  attribute revision, value integer;
  entity timeline-anchor, owns anchor-id @key, owns revision @card(1..1);
```

The anchor isn't linked to the versions. Its `anchor-id` is derived deterministically from the timeline's identity: the fact type followed by each subject role and its player's key, in a canonical order (e.g. `employment/employee=person:P-1001`). A `FactId` timeline uses the fact type and the id value instead. As a result:
- Reads and the fact schema are unchanged. Raw TypeQL queries from the blog posts work as they are, with no extra hop.
- Identity gets a real `@key` after all. Two writers that both create the anchor for a new timeline conflict on the key (the last row of the table above). This resolves the `@key` problem raised in `notes.md`.

**Behaviour.**
- The splice (§4.2) reads the anchor in step 1 and writes it in step 4. The write inserts the anchor with `revision 1` if it doesn't exist yet, and otherwise sets `revision` to the old value plus one.
- An `[STC2]` isolation conflict at commit is raised as `ConcurrentWriteError`. It is retryable. By default the library re-reads, re-plans and retries up to 3 times, with jitter, taking a new `T` each time. `retries=0` turns this off.
- Raw TypeQL writes to a fact (§5.6) aren't protected unless they also bump the anchor. `Employment.tql.bump_anchor(...)` renders the statement. `fb.check()` (§6) reports any overlaps that get through.

The spike only covered two writers on one server with a fixed commit order. It shows that overlaps really happen without the anchor, but it doesn't measure how often retries will be needed under realistic contention. That belongs in the performance work (§9).

### 4.5 Batching

```python
with fb.transaction() as tx:              # one system time, one commit
    tx.timeline(Employment, employee=alex).patch(daily_rate=211.0, valid_from=feb15)
    tx.timeline(Employment, employee=sam).end(sep1)
```

`tx.insert(entity)` and `tx.update(entity)` write entities in the same commit, so a new entity and the facts about it succeed or fail together. They run at once, so later writes in the transaction can refer to them.

Writes inside one transaction are planned against an in-memory overlay. 
Several ops on the same timeline compose, and only the net result is written. 
This avoids versions that open and close at the same instant `T`.

## 5. Public API

### 5.1 Connecting

```python
fb = FactBase.connect("localhost:1729", database="payroll",
                      model=[Person, Company, Employment],   # or a Model (§3)
                      username="admin", password="...",       # required: there are no default credentials
                      tls=False, clock=SystemClock())
fb.migrate()
```

`tls=True` encrypts the connection and checks the server's certificate against the system's trusted certificates. `fb.close()` closes the connection; `with FactBase.connect(...) as fb:` closes it on leaving the block.

To share one connection between several fact bases, or with other code, open the driver yourself and pass it in. The fact base then never closes it:

```python
driver = open_driver("localhost:1729", username="admin", password="...", tls=False)
fb = FactBase(driver, "payroll", [Person, Company, Employment])
...
driver.close()
```

### 5.2 Timelines: the main handle

A timeline is one fact's identity. Most calls go through its handle, a `TimelineHandle`:

```python
alex = fb.insert(Person(person_id="P-1001", full_name="Alex Smith"))   # entities are plain, not temporal
fb.update(Person(person_id="P-1001", full_name="Alex Smyth"))         # overwritten in place, with no history
acme, globex = Company.ref("Acme"), Company.ref("Globex")             # refs by key, no round trip

emp = fb.timeline(Employment, employee=alex)

# writes
emp.put(employer=acme, daily_rate=100.0, valid_from=jan1)             # Replace
emp.patch(daily_rate=211.0, valid_from=feb15)                         # Patch
emp.patch(employer=globex, daily_rate=250.0, valid_from=mar1)
emp.end(sep1)                                                         # Retract [sep1, ∞)
emp.retract(valid_from=..., valid_to=...)                             # Retract over an interval; no args = everything

# reads
emp.get(valid_at=mar20)                        # current belief: Version | None
emp.get(valid_at=mar20, known_at=mar20_noon)   # belief as of then
emp.history(known_at=None)                     # Timeline: valid-time timeline as believed at known_at (default now)
emp.audit()                                    # every version, superseded ones included (the six-row table)
emp.believed_since(valid_at=mar20)             # when what we now believe about mar20 was first recorded
```

The one-liner from `notes-two.md` is shorthand for this:

```python
fb.get(Employment, employee=alex, valid_at=t)
```

(`from=` as written in the notes can't be used, because `from` is a Python keyword. Using the identifying role names as keyword arguments reads better and generalises to N subjects.)

### 5.3 Results

```python
@dataclass(frozen=True)
class Version(Generic[F]):
    fact: F                     # Employment(employee=Person.ref("P-1001"), employer=Company.ref("Acme"), daily_rate=211.0)
    valid: Interval             # [from, to); to=None means open
    system: Interval
    iid: str                    # for escape hatches
    # is_current: True while the version is still believed (no system end)

@dataclass(frozen=True)
class WriteResult:
    at: datetime                # the write's system time
    superseded: int             # versions closed in system time
    asserted: int               # versions inserted
```

`Version` forwards attribute access to `fact`, so `v.daily_rate` works. Role players come back as `Ref`s. `fb.load(ref)` fetches the entity's attributes when they are needed. History is returned as a `Timeline` sequence. It has `.at(t)`, `.to_rows()` and `.to_pandas()` (the last needs an optional extra). `.coalesced()` merges adjacent versions with equal content into `Period`s (a fact and a valid interval), since the library never merges them when it stores them (§4.1), and `.gaps(within=...)` lists the valid time in which the fact didn't hold.

A version's system start is when that version was stored, which isn't always when its belief began: a write re-records the unchanged parts of the versions it splits (§4.1). `believed_since(valid_at=...)` looks through those re-recordings, to when the belief about `valid_at` was first recorded and held without a break.

Every write returns a `WriteResult`. A write that changes nothing (§4.1) returns `superseded == asserted == 0`.

### 5.4 Strings instead of classes

Everywhere a fact class is accepted, its TypeQL label is accepted too: `fb.get("employment", employee=alex, valid_at=t)`. The class is the model's, or else is built with `Fact.from_schema`. Only labels are accepted, never Python class names. This serves users who don't want to declare classes for a schema that already exists.

### 5.5 Queries across timelines

```python
fb.find(Employment, employer=acme, valid_at=mar25, known_at=mar25_noon)   # any role, not only subjects
fb.find(Employment, where=F.daily_rate > 200, valid_at=mar25)
fb.find(Employment, employer=acme, valid_during=Interval(jan1, apr1))  # every version overlapping Q1, as believed now

snap = fb.snapshot(valid_at=mar20, known_at=mar25_noon)    # one point on both axes for every fact read through it
snap.find(Employment, employer=acme)                       # "joining at a consistent point" (post 2)

fb.diff(Employment, valid_at=mar25, known_at=(mar25_noon, None))   # reconciliation: what was believed then vs now
fb.changes(system_at=apr1)                                          # audit: versions opened or closed at a system instant, of the model's fact types
fb.revisions(since=apr1, until=may1)                                # audit log: a Revision for each system time in [since, until) that recorded something
fb.facts_about(alex, known_at=...)                                  # every bitemporal fact alex takes part in
fb.timelines(Employment)                                            # a handle on every timeline ever recorded, retracted ones included
```

`diff` returns `(then: Version | None, now: Version | None)` pairs per timeline, wherever they differ. It answers the headline questions from both posts ("was anyone paid at a corrected rate?", "who was billed to the wrong employer?") with no TypeQL.

### 5.6 Escape hatches, in increasing order of rawness

1. **TypeQL filter inside a library query.** This is the idea from `notes.md`. The user supplies the pattern and the library adds the temporal predicate and decodes the results:
   ```python
   fb.find(Employment, match='$f links (employer: $c); $c has name "Acme";', valid_at=t)
   ```
   `$f` is bound to the fact. The library appends `true == holds-as-of($f, ...)` and its own fetch.
2. **Fragments**, for writing your own queries: `Employment.tql.holds_as_of("$e", vt, tt)` returns a pattern string. `tql.literal(dt)` formats values.
3. **Raw queries**: `fb.schema()` returns the full TypeQL schema the library defines for the model. `fb.query(typeql, mode="read")` returns driver results; `mode` is `"read"`, `"write"` or `"schema"`, and write and schema queries are committed. `fb.transaction()` exposes `.raw` with the driver transaction, so raw TypeQL and library writes can share one commit. Raw queries can call the generated schema functions (`holds-as-of`, `holds-at`, `overlapping-current-facts`), which are ordinary TypeDB functions available to any client. Once anchors are added (§4.4), raw writes to fact versions should bump the timeline's anchor.
4. **The driver**: `fb.driver` is the underlying TypeDB driver, for anything the library doesn't cover, such as managing databases or users. Nothing done through it is checked by the library.

## 6. Enforcement

| Invariant                                                                                                      | Enforced by                                                           |
|:---------------------------------------------------------------------------------------------------------------|:----------------------------------------------------------------------|
| Timestamps present and single-valued; fact shape                                                               | TypeDB schema (`@card`, types)                                        |
| Entity identity                                                                                                | TypeDB `@key`                                                         |
| No two current versions of a timeline overlap in valid time                                                    | Per-write check (§4.2 step 5); `fb.check()` checks the whole database |
| System time is append-only: versions aren't deleted, `system-to` is set once, valid time isn't edited in place | The single write path; `fb.check()` checks `system-from < system-to`  |
| System time is monotonic per timeline                                                                          | Clock guard (§4.3)                                                    |
| Concurrent writes to one timeline don't interleave                                                             | TypeDB isolation conflicts (same version only); timeline anchor for all cases, Later (§4.4) |

Raw writes (§5.6) can break the rows the schema can't express. `fb.check()` (also available as a CLI command, `bitemporal check`) runs every invariant query and reports violations. It is meant for CI and scheduled jobs.

**Erasure.** An append-only store conflicts with GDPR-style deletion. `fb.purge(timeline)` really deletes a timeline. It requires `confirm=True`, it's logged, and it's the only sanctioned delete.

## 7. Package layout

The public API is what `bitemporal` exports, plus the `bitemporal.tql` module. Every other module is internal, marked with a leading underscore, and can change without notice.

```
bitemporal/
  __init__.py      the public API
  tql.py           TypeQL fragments for your own queries: Employment.tql, tql.literal
  _fields.py       Field; field kinds and cardinalities; naming rules; annotation parsing
  _values.py       checking and normalising scalar values (types, time zones, finiteness)
  _records.py      Ref, the Key, Subject and Role markers, Entity, FactId, Fact (immutable, on a shared base); coercing field values
  _coercion.py     checking a write's or search's arguments against a fact type: identity, content, filters
  _model.py        Model: the entity and fact types one fact base manages
  _schema/         everything about TypeDB schemas:
    __init__.py      TypeQL define generation, including the overlap function each schema needs
    definitions.py   reading define text, exported or generated, into one Definition per type and each function's text
    migration.py     plan_migration: a MigrationPlan of the SchemaChanges that bring a live schema in line with the model
    introspection.py building classes from a database's schema: from_schema
    typeql/          static TypeQL (base schema, generic functions)
  _interval.py     Interval, half-open arithmetic, UNTIL_NEXT_CHANGE
  _edits.py        UNSET, Add, Remove: patch values that clear a field or edit a sequence field
  _splice.py       Replace, Patch, Retract; plan_splice: pure planner; TimelineOverlay: a transaction's changes composed in memory
  _queries.py      every TypeQL query the library sends; literal formatting
  _entities.py     inserting, updating and reading entities
  _reading.py      reading versions of any fact type through filter stages, and decoding them
  _filters.py      F and where= conditions: comparisons on a fact's attributes
  _searching.py    reads across timelines: find, facts_about, diff, changes
  _timeline.py     Timeline, TimelineHandle: one timeline's reads, and writes each committed on their own; when a belief began
  _writing.py      writing one timeline within a transaction: clock guard, net plan, overlap check
  _transaction.py  Transaction, TimelineWriter: several writes with one system time and one commit
  _fact_base.py    FactBase: connecting, migrating, entities, raw queries; Snapshot
  _results.py      Version, Period, WriteResult, Revision, BeliefChange
  _checks.py       invariant queries, fb.check(), Violation
  _cli.py          the bitemporal command: bitemporal check
  _clock.py        Clock, SystemClock, FixedClock
  _errors.py       BitemporalError and its subclasses (below)
  _context.py      the connection, model, clock and time handling a fact base shares with its timelines
  _driver.py       transactions, commit errors by TypeDB error code, decoding driver values
```

Errors all derive from `BitemporalError`: `ModelError` (an invalid model class), `InvalidFactError` (an invalid value, time or interval), `EntityNotFoundError`, `EntityExistsError`, `GapError`, `OverlapError`, `ClockSkewError`, `ConcurrentWriteError`, `SchemaMismatchError` (a schema the library can't read or change), and `DestructiveChangeError` (from `migrate()`). `ModelError` is also a `TypeError`, `EntityNotFoundError` a `LookupError`, and `InvalidFactError` and `GapError` are also `ValueError`s.

Dependencies: `typedb-driver` 3.x and Python 3.11+. `Timeline.to_pandas()` needs the optional `pandas` extra. Development uses `pytest`, `hypothesis`, `ruff` and `mypy`.

Testing: `_splice.py` and `_queries.py` are pure and get most of the tests (unit and property-based). The integration suite runs against TypeDB in Docker and replays the scenarios from both blog posts, asserting the six-row tables and the answers to every query in them. Those posts become the acceptance tests.

## 8. Status

**Done:**
- Model definition and schema generation; `put`, `patch`, `end` and `retract`; `get`, `history` and `audit`; the per-write overlap check; the clock guard; raw-query escape hatch; the blog scenarios passing.
- `find`, `snapshot`, `diff`, `changes` and `facts_about`; multi-op transactions with the overlay; the string API and `from_schema`; TypeQL fragments (`Employment.tql`, §5.6); `fb.check()` and the CLI.
- `migrate()` diffs; `FactId` timelines; multi-valued content deltas; pandas export.
- `fb.update()` and entity writes in transactions; `revisions()`; `find(valid_during=...)`; `timelines()`.
- `believed_since()`; `Timeline.coalesced()` and `Timeline.gaps()`.

**Later:** timeline anchors with conflict retry, for safe concurrent writers (§4.4); turning an existing non-temporal attribute or relation into a fact, with a data migration (the step 0 to step 2 path from post 1); sugar for temporal entity attributes (`full_name: Temporal[str]`, which generates a fact type); `fb.purge()` for erasure (§6); async.

## 9. Deferred: performance

Performance is deliberately left until after the PoC. Things to look at then:
- `get` relies on the no-overlap invariant: it reads every version that holds at `valid_at`, which is at most one, and raises `OverlapError` if it finds more.
- `history`, `audit` and the per-write overlap check scan every version of a timeline. Long-lived, frequently corrected timelines need benchmarking.
- `timelines()` reads every version of the fact type to find their identities, and `revisions()` with no bounds reads every version in the database.
- How often conflict retries fire under realistic contention, once anchors exist (§4.4).
