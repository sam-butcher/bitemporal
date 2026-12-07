# Errors

Every error the library raises derives from `BitemporalError`, except the `RuntimeError` raised when a
transaction is used outside its `with` block. Errors from TypeDB itself, such as a failed raw query, pass
through from the driver unchanged.

| Error                    | Also subclasses | Raised when                                                                                           |
|:-------------------------|:----------------|:------------------------------------------------------------------------------------------------------|
| `ModelError`             | `TypeError`     | a class isn't a valid entity or fact, a model is inconsistent, or a type isn't in the model           |
| `SchemaMismatchError`    | `ModelError`    | a database type isn't one the library could have defined, or `migrate()` meets a change it won't make |
| `InvalidFactError`       | `ValueError`    | a value, time or interval passed to the library is invalid                                            |
| `GapError`               | `ValueError`    | a patch covers valid time in which the timeline has no version                                        |
| `EntityNotFoundError`    | `LookupError`   | an entity that a read or write refers to doesn't exist                                                |
| `EntityExistsError`      |                 | an inserted entity's key is already in use                                                            |
| `OverlapError`           |                 | a write would leave a timeline's current versions overlapping                                         |
| `ClockSkewError`         |                 | a write's system time isn't later than the timeline's latest system time                              |
| `ConcurrentWriteError`   |                 | a concurrent transaction changed the same data; retry the write                                       |
| `DestructiveChangeError` |                 | `migrate()` found changes that could invalidate data, and `allow_destructive` wasn't set              |
