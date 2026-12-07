# Fact bases

A `FactBase` is a TypeDB database that holds the facts of one [model](modelling.md). The examples from here
on use the model from [Defining a model](modelling.md). Its `Company` type is a subtype that no fact names,
so the model lists it.

## Connecting

```python
fb = FactBase.connect("localhost:1729", database="payroll", model=[Employment, Company],
                      username="admin", password="...", tls=False, clock=None)
...
fb.close()
```

`FactBase.connect` opens its own TypeDB driver, which `fb.close()` closes. Used as a context manager,
`with FactBase.connect(...) as fb:`, it closes on exit. There are no default credentials. `tls=True`
encrypts the connection, and verifies the server's certificate against the system's trusted certificates.

To share one connection between fact bases, or with other code, open the driver yourself. A fact base never
closes a driver it was given:

```python
driver = open_driver("localhost:1729", username="admin", password="...", tls=False)
fb = FactBase(driver, "payroll", [Employment, Company])
...
driver.close()
```

`fb.driver`, `fb.database`, `fb.model` and `fb.clock` return what the fact base was created with. `fb.model`
grows when you name a fact type by a label it doesn't contain (see [types from an existing
schema](modelling.md#types-from-an-existing-schema)).

## Clocks

System time comes from a clock, never from the caller. The default clock, `SystemClock()`, reads the UTC
wall clock. `FixedClock(at)` moves only when you call `clock.set(at)` or `clock.advance(timedelta)`, which
suits tests and backfills. Any object whose `now()` returns a timezone-aware `datetime` works as a clock.

A write raises `ClockSkewError` if its system time isn't later than the latest system time already on its
timeline, so a clock that goes backwards can't record history out of order.

## Migrating the schema

```python
fb.migrate()                          # creates the database if needed, and brings its schema in line
fb.migrate(dry_run=True)              # the changes it would make, without making them
fb.migrate(allow_destructive=True)    # also make changes that could invalidate existing data
```

`migrate()` compares the schema the model needs, including the library's own types and functions, with the
database's, and applies the differences in one schema transaction. It returns the changes as
`SchemaChange`s, whose `str()` is the TypeQL. Run again, it finds nothing to change and returns `[]`.

`migrate()` never touches types or functions the model doesn't declare, so other applications and models
can share the database. Likewise, it leaves an entity type's `plays` alone for facts outside the model.

- **Additive** changes are always applied: new types; new `owns`, `relates` and `plays`; a looser `@card`;
  and removing `@abstract`. None of these can invalidate existing data.
- **Destructive** changes are the rest: removals, a tighter or different annotation, a new supertype or value
  type, and making a type abstract. Unless `allow_destructive=True`, `migrate()` raises
  `DestructiveChangeError` listing them, and changes nothing. TypeDB still rejects any change that existing
  data violates.
- A few changes raise `SchemaMismatchError`, and must be made by hand: turning an entity type into a
  relation type, turning a role into a subject or back, and removing an attribute's value type.

## Entities

```python
alex = fb.insert(Person(person_id="P-1001", full_name="Alex Smith"))   # returns Person.ref("P-1001")
fb.update(Person(person_id="P-1001", full_name="Alex Smyth"))          # overwritten in place
fb.load(alex)                                                          # Person(person_id="P-1001", ...)
```

- `fb.insert(entity)` returns a [`Ref`](modelling.md#referring-to-entities) to the new entity, and raises
  `EntityExistsError` if an entity with the same key exists.
- `fb.update(entity)` finds the stored entity with the same key, and replaces its attributes with the given
  ones. Entities have no history, so the old values are lost. Only attributes the class declares are
  changed. It raises `EntityNotFoundError` if there's no such entity.
- `fb.load(ref)` returns the entity a `Ref` refers to, or raises `EntityNotFoundError`.

The entity's type must be in the model. To write entities in the same commit as facts about them, use a
[transaction](writing.md#transactions).

## Checking a database

Raw TypeQL writes can break the library's invariants. `fb.check()` checks each invariant, and returns a
`Violation` for each problem, or `[]` if the database is consistent:

| `Invariant`       | Meaning                                                  |
|:------------------|:---------------------------------------------------------|
| `OVERLAP`         | current versions of one timeline overlap in valid time   |
| `SYSTEM_INTERVAL` | a version's `system-to` isn't after its `system-from`    |
| `VALID_INTERVAL`  | a version's `valid-to` isn't after its `valid-from`      |

A `Violation` holds the `invariant`, the `fact_label` of the versions involved, and their `iids`. `check()`
doesn't use the model: it covers every fact type in the database.

The `bitemporal check` command runs the same checks, for CI or scheduled jobs:

```sh
BITEMPORAL_PASSWORD=... bitemporal check --address localhost:1729 --database payroll --username admin [--tls]
```

It prints each violation, and exits with 0 if the database is consistent, 1 if there are violations, and 2
on a usage error. It reads the password from `BITEMPORAL_PASSWORD`, so the password doesn't appear in
process listings or shell history.
