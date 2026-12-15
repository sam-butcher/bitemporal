# typedb-bitemporal

Enforced bitemporal facts on [TypeDB](https://typedb.com), without writing TypeQL.

Every fact has two timelines: **valid time**, when it was true in the world, and **system time**, when
the database believed it. This library keeps both. Corrections never overwrite or delete anything,
so you can always ask what was believed at any point in the past.

Status: early development.

## Install

```sh
pip install typedb-bitemporal
```

The package imports as `bitemporal`. It needs Python 3.11 or later, and a TypeDB 3.15 server: the driver's
version must match the server's minor version.

## Example

```python
from datetime import datetime, timezone
from bitemporal import Entity, Fact, FactBase, Key, Role, Subject

class Person(Entity):
    person_id: Key[str]
    full_name: str

class Company(Entity):
    name: Key[str]

class Employment(Fact):
    employee: Subject[Person]   # identifies the timeline
    employer: Role[Company]     # versioned content
    daily_rate: float           # versioned content

def utc(*args):
    return datetime(*args, tzinfo=timezone.utc)

fb = FactBase.connect("localhost:1729", database="payroll", model=[Employment],
                      username="admin", password="...")
fb.migrate()

alex = fb.insert(Person(person_id="P-1001", full_name="Alex Smith"))
acme = fb.insert(Company(name="Acme"))
fb.update(Person(person_id="P-1001", full_name="Alex Smyth"))  # entities aren't temporal: overwritten in place

emp = fb.timeline(Employment, employee=alex)
first = emp.put(employer=acme, daily_rate=100.0, valid_from=utc(2026, 1, 1))
emp.patch(daily_rate=211.0, valid_from=utc(2026, 2, 15))   # a later correction

emp.get(valid_at=utc(2026, 2, 25))                           # what we believe now: 211
emp.get(valid_at=utc(2026, 2, 25), known_at=first.at)        # what we believed before it: 100
emp.history()                                                # the timeline as currently believed
emp.audit()                                                  # every version ever recorded
fb.close()
```

## Documentation

- [Concepts and a first example](docs/README.md)
- [Defining a model](docs/modelling.md): entities, facts, and the TypeQL schema generated from them.
- [Fact bases](docs/fact-bases.md): connecting, migrating the schema, entities, and checking a database.
- [Writing facts](docs/writing.md): `put`, `patch`, `end` and `retract`, and transactions.
- [Reading facts](docs/reading.md): one timeline's history, and queries across timelines.
- [Accessing TypeQL](docs/typeql.md): TypeQL fragments, raw queries, and the driver.
- [Errors](docs/errors.md): what the library raises, and when.

## Examples

- [A regulatory report as of a past date](examples/regulatory-report): reproduce a report as filed, and
  restate it with later corrections.
- [An auditable log of agent decisions](examples/agent-decisions): check each decision against what the
  agent knew when it made it.

## Development

```sh
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/pytest tests/unit
.venv/bin/ruff check src tests   # lint
.venv/bin/mypy                    # type-check src
```

The integration tests need a TypeDB server. The driver's version must match the server's minor
version.

```sh
docker run -d --rm --name bitemporal-dev -p 11729:1729 typedb/typedb:3.15.0
BITEMPORAL_TEST_TYPEDB=127.0.0.1:11729 .venv/bin/pytest
```

Each test creates and deletes its own database. Integration tests are skipped when
`BITEMPORAL_TEST_TYPEDB` is unset.
