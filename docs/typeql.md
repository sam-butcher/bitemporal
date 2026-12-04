# Accessing TypeQL

The library covers bitemporal reads and writes, but TypeQL is always available, at four levels.

## 1. A TypeQL filter inside a library query

`find`'s `match=` takes a raw TypeQL pattern in which `$f` is the fact. The library adds the time condition
and its own reads, and decodes the results as usual:

```python
fb.find(Employment, match='$f links (employer: $c); $c has name "Acme";', valid_at=mar25)
```

## 2. Fragments for your own queries

`bitemporal.tql` writes the time conditions, so your own queries don't have to:

```python
from bitemporal import tql

Employment.tql.holds_at("$e", mar25)
# '$e isa employment; true == holds-at($e, 2026-03-25T00:00:00Z);'
Employment.tql.holds_as_of("$e", mar25, mar25_noon)
# '$e isa employment; true == holds-as-of($e, 2026-03-25T00:00:00Z, 2026-03-25T12:00:00Z);'
tql.literal(Decimal("12.50"))   # '12.50dec'
```

- `SomeFact.tql.holds_at(variable, valid_at)`: `variable` is a version of the fact type that holds at
  `valid_at` under current belief.
- `SomeFact.tql.holds_as_of(variable, valid_at, known_at)`: ...that held at `valid_at`, as believed at
  `known_at`.
- `tql.literal(value)`: a string, boolean, integer, float, `Decimal`, `date` or timezone-aware `datetime` as a
  TypeQL literal.

Fragments are checked like any other input: times must be timezone-aware, and variables must be TypeQL
variables such as `$e`.

## 3. Raw queries

```python
fb.query('match $e isa person, has full-name $n; fetch { "name": $n };')
fb.query("insert ...", mode="write")
fb.schema()
```

- **`fb.query(typeql, *, mode="read")`** runs a query in a transaction of its own, and returns the fetch
  documents or concept rows, or `None` for a query with neither. `mode` is `"read"`, `"write"` or
  `"schema"`; write and schema queries are committed.
- **`fb.schema()`** returns the TypeQL schema the library defines for the model.
- **`tx.raw`**, inside a [transaction](writing.md#transactions), is the driver's transaction, so raw TypeQL
  and the library's writes share one commit.

The schema defines three functions any query can call:

| Function                                    | Returns                                                               |
|:--------------------------------------------|:----------------------------------------------------------------------|
| `holds-at($f, $valid-at)`                   | whether version `$f` holds at `$valid-at` under current belief        |
| `holds-as-of($f, $valid-at, $known-at)`     | whether `$f` held at `$valid-at`, as believed at `$known-at`          |
| `overlapping-current-facts()`               | pairs of current versions of one timeline that overlap in valid time  |

Stored facts follow the [generated schema](modelling.md#generated-schema): each version is a relation with
the timestamps `valid-from`, `valid-to`, `system-from` and `system-to`, and a missing `-to` means open. So the
data can be queried, and written, with plain TypeQL.

Raw writes aren't checked by the library. A raw write to fact versions can break its rules: for example, by
leaving overlapping versions or editing a version in place. `fb.check()` finds such problems
([checking a database](fact-bases.md#checking-a-database)).

## 4. The driver

`fb.driver` is the underlying TypeDB driver, for anything the library doesn't cover, such as managing
databases or users. Nothing done through it is checked by the library.
