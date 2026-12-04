# bitemporal documentation

`bitemporal` stores facts in TypeDB with two kinds of time, and enforces the rules that keep them
consistent, so you can model and query bitemporal data without writing TypeQL.

- [Defining a model](modelling.md): entities, facts, and the TypeQL schema generated from them.
- [Fact bases](fact-bases.md): connecting, migrating the schema, entities, and checking a database.
- [Writing facts](writing.md): `put`, `patch`, `end` and `retract`, and transactions.
- [Reading facts](reading.md): one timeline's history, and queries across timelines.
- [Escape hatches](escape-hatches.md): TypeQL fragments, raw queries, and the driver.
- [Errors](errors.md): what the library raises, and when.

## Concepts

**Valid time** is when something was true in the world. **System time** is when the database believed it.
A correction changes what's believed about the past without losing what was believed before: both are kept,
and every read can ask what was true at a valid time, as believed at a system time.

A **fact** is something that holds over valid time, such as an employment or a salary. Its **identity**
says which fact it is (Alex's employment), and its **content** says what it holds (the employer and the
daily rate). All the versions of one fact share an identity, and make up its **timeline**.

A **version** is the fact's content over one interval of valid time, believed over one interval of system
time. Versions are never deleted or edited: a write closes versions in system time and inserts new ones.
At any system time, the versions of a timeline that are believed don't overlap in valid time.

An **entity** is something facts are about, such as a person or a company. Entities aren't temporal: their
attributes are overwritten in place. A value that needs history belongs in a fact.

Every interval is half-open, `[start, end)`, and an end of `None` means open-ended. Every time passed to the
library must be a timezone-aware `datetime`; naive datetimes and bare `date`s are rejected. Times come back
in UTC.

The library sets system time itself, from a [clock](fact-bases.md#clocks): you never pass it.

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
    alex = fb.insert(Person(person_id="P-1001", full_name="Alex Smith"))
    acme = fb.insert(Company(name="Acme"))

    emp = fb.timeline(Employment, employee=alex)
    emp.put(employer=acme, daily_rate=100.0, valid_from=utc(2026, 1, 1))
    emp.patch(daily_rate=211.0, valid_from=utc(2026, 2, 15))       # recorded later: a correction

    emp.get(valid_at=utc(2026, 2, 25)).daily_rate                  # 211.0, as believed now
    emp.history()                                                  # the timeline as believed now
    emp.audit()                                                    # every version ever recorded
```

The public API is everything `bitemporal` exports, plus the `bitemporal.tql` module. Other modules are
internal and can change without notice.
