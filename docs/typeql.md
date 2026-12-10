# Accessing TypeQL

The library handles bitemporal reads and writes, but you can use TypeQL directly at four levels.

## 1. Filtering a library query

`find`'s `match=` takes a TypeQL pattern in which `$f` is the fact. The library adds the time conditions,
and decodes the results as usual:

```python
fb.find(Employment, match='$f links (employer: $c); $c has name "Acme";', valid_at=mar25)
```

## 2. Fragments for your own queries

`bitemporal.tql` writes the time conditions for your own queries:

```python
from bitemporal import tql

Employment.tql.holds_at("$e", mar25)
# '$e isa employment; true == holds-at($e, 2026-03-25T00:00:00Z);'
Employment.tql.holds_as_of("$e", mar25, mar25_noon)
# '$e isa employment; true == holds-as-of($e, 2026-03-25T00:00:00Z, 2026-03-25T12:00:00Z);'
tql.literal(Decimal("12.50"))   # '12.50dec'
```

- `SomeFact.tql.holds_at(variable, valid_at)` matches versions of the fact type that hold at `valid_at`, as
  believed now.
- `SomeFact.tql.holds_as_of(variable, valid_at, known_at)` matches versions that held at `valid_at`, as
  believed at `known_at`.
- `tql.literal(value)` writes a string, boolean, integer, float, `Decimal`, `date` or timezone-aware
  `datetime` as a TypeQL literal.

The arguments are validated: times must be timezone-aware, and variables must be TypeQL variables such as
`$e`.

## 3. Raw queries

```python
fb.query('match $e isa person, has full-name $n; fetch { "name": $n };')
fb.query("insert ...", mode="write")
fb.schema()
```

- **`fb.query(typeql, *, mode="read")`** runs a query in its own transaction, and returns the fetched
  documents or concept rows, or `None` if the query returns neither. `mode` is `"read"`, `"write"` or
  `"schema"`. Write and schema queries are committed.
- **`fb.schema()`** returns the TypeQL schema the library generates for the model.
- **`tx.raw`**, in a [transaction](writing.md#transactions), is the driver's transaction, so raw queries
  commit with the library's writes.

The schema defines three functions that any query can call:

| Function                                    | Returns                                                               |
|:--------------------------------------------|:----------------------------------------------------------------------|
| `holds-at($f, $valid-at)`                   | whether version `$f` holds at `$valid-at`, as believed now            |
| `holds-as-of($f, $valid-at, $known-at)`     | whether `$f` held at `$valid-at`, as believed at `$known-at`          |
| `overlapping-current-facts()`               | pairs of current versions of one timeline that overlap in valid time  |

Each stored version is a relation, following the [generated schema](modelling.md#generated-schema), with
the timestamps `valid-from`, `valid-to`, `system-from` and `system-to`. A missing `-to` timestamp means
open-ended. You can query and write this data with plain TypeQL.

The library doesn't check raw writes. A raw write to fact versions can break its invariants, for instance by
leaving versions that overlap, or by editing a version in place. `fb.check()` finds such problems (see
[checking a database](fact-bases.md#checking-a-database)). Raw writes also don't update the timeline's
`timeline-lock`, so a library write running at the same time won't conflict with them.

## 4. The driver

`fb.driver` is the TypeDB driver, for anything the library doesn't cover, such as managing databases or
users. The library doesn't check anything done through it.
