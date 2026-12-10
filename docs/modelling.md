# Defining a model

Entities and facts are Python classes. The library generates the TypeQL schema from them, and checks each
class when it's defined, raising `ModelError` for anything it can't map.

```python
from collections.abc import Sequence
from decimal import Decimal
from bitemporal import Entity, Fact, FactId, Field, Key, Role, Subject

class Person(Entity):
    person_id: Key[str]
    full_name: str
    nickname: str | None
    emails: Sequence[str]

class Organisation(Entity, abstract=True):
    name: Key[str]

class Company(Organisation):
    pass

class Employment(Fact):
    employee: Subject[Person]                 # identifies the timeline
    employer: Role[Organisation]              # versioned content: a Company, or any other subtype
    manager: Role[Person] | None
    daily_rate: float = Field(name="day-rate")
    skills: Sequence[str]
```

## Entities

An `Entity` subclass is a TypeDB entity type. Every concrete entity type needs exactly one `Key[T]`
attribute, which facts use to refer to it. Subclasses inherit their supertype's fields, so an abstract
supertype can declare the key its subtypes share. `abstract=True` makes a type abstract: it can't be
instantiated or referred to directly.

Entity attributes are plain TypeDB attributes, with no history.

## Facts

A `Fact` subclass is a TypeDB relation type that subtypes `bitemporal-fact`. Each of its fields is either
identity or content:

- **Identity** says which timeline a fact belongs to, and never changes. It's either one or more
  `Subject[E]` roles, or a single `FactId[T]` attribute for facts that no set of role players identifies,
  such as an invoice identified by its number.
- **Content** is every other field. Each write records new content over an interval of valid time.

A `FactId` fact also needs at least one required `Role`, because TypeDB doesn't keep a relation that has no
role players. A fact type can't subclass another fact type.

## Field types

| Python                                                             | TypeQL                                                                       |
|:-------------------------------------------------------------------|:-----------------------------------------------------------------------------|
| class `Employment`, field `daily_rate`                             | `employment`, `daily-rate` (kebab-case)                                      |
| `str` / `int` / `float` / `bool` / `Decimal` / `date` / `datetime` | `string` / `integer` / `double` / `boolean` / `decimal` / `date` / `datetime-tz` |
| `T`                                                                | `@card(1..1)`: required                                                      |
| `T \| None`                                                        | `@card(0..1)`: optional, `None` by default                                   |
| `Sequence[T]`                                                      | `@card(0..)`: any number, `()` by default                                    |
| `Key[T]` (entities only)                                           | `@key`                                                                       |
| `Subject[E]` (facts only)                                          | `relates <role> as subject`, and `E plays <fact>:<role>`                     |
| `Role[E]`, `Role[E] \| None`, `Sequence[Role[E]]` (facts only)     | `relates <role>` with the matching card                                      |
| `Role[A \| B]` (also `Subject[A \| B]`)                            | one role that `A` and `B` both play                                          |
| `FactId[T]` (facts only)                                           | an attribute that subtypes `fact-id`, copied onto every version              |
| `class B(A)` for entities                                          | `entity b sub a`                                                             |

A sequence's elements are distinct and sorted, because TypeDB stores them as a set. `None` and `Sequence` go
outside a marker: `Role[E] | None` and `Sequence[Role[E]]`, not `Role[E | None]`.

Values are checked and converted when an instance is created. An `int` is accepted for a `float` or
`Decimal` field, but a `bool` isn't accepted as a number, and infinite and NaN values are rejected.
Datetimes must be timezone-aware, and are converted to UTC.

## Names

A type's label is its class name in kebab-case, and a field's label is its name with `_` replaced by `-`.
Override them with `class Employment(Fact, label="job")` and `daily_rate: float = Field(name="day-rate")`.
On a role, `Field(name=...)` sets the role's name.

Some names are reserved:

- A field can't be named after one of the API's keyword arguments (`valid_from`, `valid_to`, `system_from`,
  `system_to`, `valid_at`, `known_at`, `on_gap`), or after anything every entity or fact already has
  (`typeql_label`, `tql`, `fields`, `content`, `identity`, `ref` and so on), which it would hide.
- A type can't use a base schema label: `bitemporal-fact`, `fact-id`, one of the four timestamps,
  `timeline-lock`, `timeline-key` or `last-write`.
- No role can be named `subject`.

## The model

A fact base manages one `Model`: the entity and fact types its schema is generated from.
`Model([Employment, Company])` also includes each fact's role players and each entity's supertypes.
Subtypes aren't discovered, so list any subtype that no fact names. A plain list of classes works anywhere
a model does.

Building a model checks that no two types share a label, and that each attribute label has one value type
across the model, since TypeQL attribute types are global. A `FactId` label can't also be used by an
ordinary attribute.

## Instances

Entity and fact instances are immutable, and compare by value. A fact's `identity()` and `content()`
return its field values by name.

## Referring to entities

Facts refer to entities by key. `Person.ref("P-1001")` returns a `Ref` to the person whose key is
`"P-1001"`, without reading the database. Wherever a role player is expected, in a fact's fields, a
timeline's identity or a `find` filter, pass either the entity or a `Ref` to it:

```python
Employment(employee=Person.ref("P-1001"), employer=Company.ref("Acme"), daily_rate=100)
```

- `fb.insert(entity)` returns a `Ref` to the entity it inserted.
- `fb.load(ref)` reads the entity a `Ref` refers to.
- Facts read from the database hold `Ref`s for their role players.
- An abstract type has no `ref`: use the entity's concrete type, such as `Company.ref("Acme")` rather than
  `Organisation.ref("Acme")`.
- Making a `Ref` doesn't check that the entity exists. A write that refers to a missing entity raises
  `EntityNotFoundError`.

## Generated schema

`fb.schema()` returns the TypeQL the library defines for the model. For the model in the
[first example](README.md#a-first-example):

```typeql
define
  attribute valid-from, value datetime-tz;    # and valid-to, system-from, system-to
  attribute fact-id @abstract;
  attribute timeline-key, value string; attribute last-write, value datetime-tz;
  relation bitemporal-fact @abstract,
    relates subject @card(0..),
    owns valid-from @card(1..1), owns valid-to @card(0..1),
    owns system-from @card(1..1), owns system-to @card(0..1);
  entity timeline-lock, owns timeline-key @key, owns last-write @card(1..1);

  relation employment sub bitemporal-fact,
    relates employee as subject @card(1..1),
    relates employer @card(1..1),
    owns daily-rate @card(1..1);
  entity person, owns person-id @key, owns full-name @card(1..1), plays employment:employee;
  ...
```

The schema also defines the functions `holds-at`, `holds-as-of` and `overlapping-current-facts`, which your
own queries can call (see [Accessing TypeQL](typeql.md)).

## Types from an existing schema

A fact type can be named by its TypeQL label instead of its class: `fb.timeline("employment", employee=...)`.
If the model has no type with that label, the library reads it from the database's schema and builds a
class for it, along with classes for the entity types its roles need. Built classes join the fact base's
model.

- `Fact.from_schema(fb, "employment")` returns the built fact class.
- `fb.model.entity_type("person")` returns a built entity class, so `fb.model.entity_type("person").ref("P-1001")`
  refers to a person.
- A built class names each field after its label: the attribute `day-rate` becomes the field `day_rate`.

Only schema shapes the library could have generated are accepted; anything else raises
`SchemaMismatchError`.
