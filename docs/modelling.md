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
supertype can declare the key its subtypes share. `abstract=True` makes the type abstract: it can't be
instantiated or referred to directly.

Entity attributes are ordinary TypeDB attributes with no history.

## Facts

A `Fact` subclass is a TypeDB relation type that subtypes `bitemporal-fact`. A fact's fields are of two
kinds:

- **Identity** says which timeline a fact belongs to. It's either one or more `Subject[E]` roles, or one
  `FactId[T]` attribute for facts that no combination of role players identifies, such as an invoice
  identified by its number. Identity can't change: it *is* the timeline.
- **Content** is every other field. It's versioned: each write records new content over an interval of
  valid time.

A `FactId` fact also needs at least one required `Role`, because TypeDB doesn't keep a relation with no role
players. Fact types can't subclass other fact types.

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

A sequence's elements are distinct and kept sorted, as TypeDB stores them as a set. `None` and sequences go
outside a marker: `Role[E] | None` and `Sequence[Role[E]]`, not `Role[E | None]`.

Values are checked and converted when an instance is created: an `int` is accepted for a `float` or
`Decimal` field, but a `bool` isn't accepted as a number, and infinite or NaN numbers are rejected.
Datetimes must be timezone-aware, and are converted to UTC.

## Names

Labels are the class name in kebab-case and field names with `_` replaced by `-`. Override them with
`class Employment(Fact, label="job")` and `daily_rate: float = Field(name="day-rate")`.
`Field(name=...)` on a role sets the role's name.

Some names are reserved:

- Field names can't be the keyword arguments of the API (`valid_from`, `valid_to`, `system_from`,
  `system_to`, `valid_at`, `known_at`, `on_gap`), or any attribute or method that every entity or fact has
  (`typeql_label`, `tql`, `fields`, `content`, `identity`, `ref` and so on), which the field would hide.
- Type labels can't be the base schema's types: `bitemporal-fact`, `fact-id` and the four timestamps.
- No role can be named `subject`.

## The model

A fact base manages one `Model`: the entity and fact types its schema is generated from.
`Model([Employment, Company])` also includes every role player of each fact and every supertype of each
entity. Subtypes aren't discovered, so list any subtype that no fact refers to. Anywhere a model is
accepted, a plain list of classes works too.

Building a model checks that no two types share a label, and that each attribute label has one value type
across the whole model, because TypeQL attribute types are global. A `FactId` label can't also be an
ordinary attribute.

## Instances

Entity and fact instances are immutable, and compare by value. Refer to an entity without loading it with
`Person.ref("P-1001")`, which gives a `Ref`. Anywhere a role player is expected, an entity instance or a
`Ref` works. Role players always come back as `Ref`s.

```python
Employment(employee=Person.ref("P-1001"), employer=Company.ref("Acme"), daily_rate=100)
```

A fact's `identity()` and `content()` give its field values by name.

## Generated schema

`fb.schema()` returns the TypeQL the library defines for the model. For the example in the
[overview](README.md#a-first-example):

```typeql
define
  attribute valid-from, value datetime-tz;    # and valid-to, system-from, system-to
  attribute fact-id @abstract;
  relation bitemporal-fact @abstract,
    relates subject @card(0..),
    owns valid-from @card(1..1), owns valid-to @card(0..1),
    owns system-from @card(1..1), owns system-to @card(0..1);

  relation employment sub bitemporal-fact,
    relates employee as subject @card(1..1),
    relates employer @card(1..1),
    owns daily-rate @card(1..1);
  entity person, owns person-id @key, owns full-name @card(1..1), plays employment:employee;
  ...
```

It also defines the functions `holds-at`, `holds-as-of` and `overlapping-current-facts`, which your own
queries can call ([escape hatches](escape-hatches.md)).

## Types from an existing schema

Fact types can be named by their TypeQL label instead of a class: `fb.timeline("employment", employee=...)`.
A label the model doesn't have is read from the database's schema, and a class is built for it, along with
classes for any entity types its roles need. Built classes join the fact base's model. To get the class
itself, use `Fact.from_schema(fb, "employment")`; a built entity class is `fb.model.entity_type("person")`,
so `fb.model.entity_type("person").ref("P-1001")` refers to a person. A built class names each field after
its label, so the attribute `day-rate` is the field `day_rate`.

Only shapes the library could have generated itself are accepted; anything else raises
`SchemaMismatchError`.
