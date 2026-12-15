# typedb-bitemporal documentation

`typedb-bitemporal` stores facts in TypeDB with two kinds of time, and enforces the rules that keep them
consistent. You model and query bitemporal data in Python, without writing TypeQL.

- [Defining a model](modelling.md): entities, facts, and the TypeQL schema generated from them.
- [Fact bases](fact-bases.md): connecting, migrating the schema, entities, and checking a database.
- [Writing facts](writing.md): `put`, `patch`, `end` and `retract`, and transactions.
- [Reading facts](reading.md): one timeline's history, and queries across timelines.
- [Accessing TypeQL](typeql.md): TypeQL fragments, raw queries, and the driver.
- [Errors](errors.md): what the library raises, and when.

## Concepts

**Valid time** is when something was true in the world. **System time** is when the database believed it.
A correction changes what the database believes about the past but keeps the old belief, so a read can ask
what was true at one valid time, as believed at one system time.

A **fact** holds over an interval of valid time: an employment, say, or a salary. Its **identity** says
which fact it is (Alex's employment); its **content** says what it holds (the employer and the daily rate).
The versions of one fact share its identity and form its **timeline**.

A **version** is a fact's content over one interval of valid time, as believed over one interval of system
time. Versions are never edited or deleted. A write closes the versions it changes, in system time, and
inserts new ones. At any system time, the believed versions of a timeline don't overlap in valid time.

An **entity** is something facts are about, such as a person or a company. Entities have no history:
updating one overwrites its attributes. Anything that needs history belongs in a fact. Facts refer to
entities by key: `Person.ref("P-1001")` refers to the person whose key is `"P-1001"` (see [referring to
entities](modelling.md#referring-to-entities)).

Intervals are half-open, `[start, end)`, and an end of `None` means open-ended. Times passed to the library
must be timezone-aware `datetime`s; naive datetimes and plain `date`s are rejected. Times come back in UTC.

You never pass system time: the library reads it from a [clock](fact-bases.md#clocks).

## A first example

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

with FactBase.connect("localhost:1729", database="payroll", model=[Employment],
                      username="admin", password="...") as fb:
    fb.migrate()
    alex = fb.insert(Person(person_id="P-1001", full_name="Alex Smith"))   # Person.ref("P-1001")
    acme = fb.insert(Company(name="Acme"))

    emp = fb.timeline(Employment, employee=alex)
    emp.put(employer=acme, daily_rate=100.0, valid_from=utc(2026, 1, 1))
    emp.patch(daily_rate=211.0, valid_from=utc(2026, 2, 15))       # recorded later: a correction

    emp.get(valid_at=utc(2026, 2, 25)).daily_rate                  # 211.0, as believed now
    emp.history()                                                  # the timeline as believed now
    emp.audit()                                                    # every version ever recorded
```

The public API is everything `bitemporal` exports, plus `bitemporal.tql`. The other modules are internal and
may change without notice.
