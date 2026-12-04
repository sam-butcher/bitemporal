# Fact bases

A `FactBase` is a TypeDB database holding the facts of one [model](modelling.md). The examples on this
page, and on the pages after it, use the model declared in [Defining a model](modelling.md), in which
`Company` is a subtype that no fact names, so it's listed.

## Connecting

```python
fb = FactBase.connect("localhost:1729", database="payroll", model=[Employment, Company],
                      username="admin", password="...", tls=False, clock=None)
...
fb.close()
```

`FactBase.connect` opens a TypeDB driver of its own, which `fb.close()` closes; `with FactBase.connect(...)
as fb:` closes it on leaving the block. There are no default credentials. `tls=True` encrypts the connection
and checks the server's certificate against the system's trusted certificates.

To share one connection between several fact bases, or with other code, open the driver yourself. The fact
base then never closes it:

```python
driver = open_driver("localhost:1729", username="admin", password="...", tls=False)
fb = FactBase(driver, "payroll", [Employment, Company])
...
driver.close()
```

`fb.driver`, `fb.database`, `fb.model` and `fb.clock` give what the fact base was made with. `fb.model`
grows when a fact type is named by a label the model lacks ([types from an existing
schema](modelling.md#types-from-an-existing-schema)).

## Clocks

The library takes system time from a clock, never from the caller. The default, `SystemClock()`, is UTC
wall-clock time. `FixedClock(at)` only moves when told to, with `clock.set(at)` or
`clock.advance(timedelta)`, for tests and backfills. Any object with a `now()` method that returns a
timezone-aware `datetime` will do.

A write fails with `ClockSkewError` if its system time isn't after the latest system time already on the
timeline, so a skewed clock can't rewrite history out of order.

## Migrating the schema

```python
fb.migrate()                          # creates the database if needed, and brings its schema in line
fb.migrate(dry_run=True)              # the changes it would make, without making them
fb.migrate(allow_destructive=True)    # also make changes that could invalidate existing data
```

`migrate()` compares the model's types, and the library's own types and functions, with the database's
schema, and makes the differences in one schema transaction. It returns the changes as `SchemaChange`s;
`str(change)` is the TypeQL. Running it again changes nothing and returns `[]`.

Types and functions the model doesn't declare are never touched, so other applications, and other models,
can share the database. For the same reason, an entity type's `plays` for a fact the model doesn't declare
is left alone.

- **Additive** changes are always made: new types, new `owns`, `relates` and `plays`, a looser `@card`, and
  removing `@abstract`. None of these can invalidate existing data.
- **Destructive** changes are everything else: removals, a tighter or different annotation, a new
  supertype or value type, and making a type abstract. If there are any, `DestructiveChangeError` lists them
  and nothing changes, unless `allow_destructive=True`. TypeDB still refuses a change that existing data
  violates.
- Some changes are never made, and raise `SchemaMismatchError` so you can make them by hand: turning an
  entity type into a relation type, turning a role into a subject or back, and removing an attribute's value
  type.

## Entities

```python
alex = fb.insert(Person(person_id="P-1001", full_name="Alex Smith"))   # returns Person.ref("P-1001")
fb.update(Person(person_id="P-1001", full_name="Alex Smyth"))          # overwritten in place
fb.load(alex)                                                          # Person(person_id="P-1001", ...)
```

- `fb.insert(entity)` raises `EntityExistsError` if an entity with its key exists.
- `fb.update(entity)` finds the stored entity by the key of the one given, and replaces its attributes with
  the given ones. Entities aren't temporal, so the old values are gone. Only the attributes the class
  declares change. It raises `EntityNotFoundError` if there's no such entity.
- `fb.load(ref)` reads an entity's attributes, and raises `EntityNotFoundError` if it doesn't exist.

The entity's type must be in the model. Entities can also be written inside a
[transaction](writing.md#transactions), together with facts about them.

## Checking a database

Raw TypeQL writes can break the rules the library keeps. `fb.check()` runs every invariant query, and
returns a `Violation` for each problem it finds, or `[]` for a consistent database:

| `Invariant`       | Meaning                                                  |
|:------------------|:---------------------------------------------------------|
| `OVERLAP`         | current versions of one timeline overlap in valid time   |
| `SYSTEM_INTERVAL` | a version's `system-to` isn't after its `system-from`    |
| `VALID_INTERVAL`  | a version's `valid-to` isn't after its `valid-from`      |

A `Violation` has the `invariant`, the `fact_label` of the versions' type, and their `iids`. The checks need
no model: they cover every fact type in the database.

The same check runs from the command line, for CI and scheduled jobs:

```sh
BITEMPORAL_PASSWORD=... bitemporal check --address localhost:1729 --database payroll --username admin [--tls]
```

It prints each violation, and exits with 0 when the database is consistent, 1 when there are violations,
and 2 for a usage error. The password comes from the environment, so it never appears in a process listing
or the shell's history.
