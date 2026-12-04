# bitemporal

Enforced bitemporal facts on [TypeDB](https://typedb.com), without writing TypeQL.

Every fact has two timelines: **valid time**, when it was true in the world, and **system time**, when
the database believed it. This library keeps both. Corrections never overwrite or delete anything,
so you can always ask what was believed at any point in the past.

Status: early development. See [`docs/`](docs/README.md) for the full API.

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

fb = FactBase.connect("127.0.0.1:1729", database="payroll", model=[Employment],
                      username="admin", password="password")
fb.migrate()

alex = fb.insert(Person(person_id="P-1001", full_name="Alex Smith"))
acme = fb.insert(Company(name="Acme"))
fb.update(Person(person_id="P-1001", full_name="Alex Smyth"))  # entities aren't temporal: overwritten in place

emp = fb.timeline(Employment, employee=alex)
emp.put(employer=acme, daily_rate=100.0, valid_from=utc(2026, 1, 1))
emp.patch(daily_rate=211.0, valid_from=utc(2026, 2, 15))   # a later correction

emp.get(valid_at=utc(2026, 2, 25))                           # what we believe now: 211
emp.get(valid_at=utc(2026, 2, 25), known_at=utc(2026, 2, 25, 12))  # what we believed then
emp.history()                                                # the timeline as currently believed
emp.audit()                                                  # every version ever recorded
```

Writes:

| Call                                         | Meaning                                                                             |
|----------------------------------------------|-------------------------------------------------------------------------------------|
| `put(valid_from=…, valid_to=…, **content)`   | The content over `[valid_from, valid_to)` becomes exactly this                      |
| `patch(valid_from=…, valid_to=…, **changes)` | Change some fields of every version in the interval; other fields keep their values |
| `end(at)`                                    | The fact stops holding at `at`                                                      |
| `retract(valid_from=…, valid_to=…)`          | The fact never held in that interval; no arguments retracts it entirely             |

`valid_to` defaults to `UNTIL_NEXT_CHANGE`: the end of the version covering `valid_from`. Pass
`valid_to=None` to mean "from `valid_from` onwards, overriding everything later".

The library sets system time itself, from a `Clock` (`SystemClock` by default; `FixedClock` for tests
and backfills). All times must be timezone-aware `datetime`s; naive datetimes and bare `date`s are rejected.

Raw TypeQL is always available: `fb.query("match ...")`. The schema includes the functions
`holds-as-of`, `holds-at` and `overlapping-current-facts` for use in your own queries. `fb.schema()`
prints everything the library defines.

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
docker run -d --rm --name bitemporal-dev -p 11729:1729 typedb/typedb:3.13.6
BITEMPORAL_TEST_TYPEDB=127.0.0.1:11729 .venv/bin/pytest
```

Each test creates and deletes its own database. Integration tests are skipped when
`BITEMPORAL_TEST_TYPEDB` is unset.
