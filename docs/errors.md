# Errors

Every error the library raises derives from `BitemporalError`. Errors from TypeDB itself, such as a failed
raw query, come from the driver unchanged.

| Error                    | Also a        | Raised when                                                                                           |
|:-------------------------|:--------------|:------------------------------------------------------------------------------------------------------|
| `ModelError`             | `TypeError`   | a class isn't a valid entity or fact, a model is inconsistent, or a type isn't in the model           |
| `SchemaMismatchError`    | `ModelError`  | a database type isn't one the library could have defined, or `migrate()` meets a change it won't make |
| `InvalidFactError`       | `ValueError`  | a value, time or interval passed to the library is invalid                                            |
| `GapError`               | `ValueError`  | a patch covers valid time in which the timeline holds no version                                      |
| `EntityNotFoundError`    | `LookupError` | an entity that a read or write refers to doesn't exist                                                |
| `EntityExistsError`      |               | an inserted entity's key is already used                                                              |
| `OverlapError`           |               | a write would leave current versions of a timeline overlapping                                        |
| `ClockSkewError`         |               | a write's system time isn't after the timeline's latest system time                                   |
| `ConcurrentWriteError`   |               | a concurrent transaction changed the same data; re-run the write                                      |
| `DestructiveChangeError` |               | `migrate()` found changes that could invalidate data, without `allow_destructive=True`                |

Using a transaction outside its `with` block raises `RuntimeError`.
