"""Exceptions raised by the library. All derive from :class:`BitemporalError`."""


class BitemporalError(Exception):
    """Base class for every error this library raises."""


class ModelError(BitemporalError, TypeError):
    """A Python model class is not a valid entity or fact definition."""


class InvalidFactError(BitemporalError, ValueError):
    """A value passed to the library is invalid: fact or entity content, a time, or an interval."""


class EntityNotFoundError(BitemporalError, LookupError):
    """A referenced entity does not exist in the database."""


class EntityExistsError(BitemporalError):
    """An entity with the same key already exists, so it can't be inserted; update it instead."""


class GapError(BitemporalError, ValueError):
    """A patch covers valid time in which the timeline holds no version."""


class OverlapError(BitemporalError):
    """Two current versions of one timeline would overlap in valid time."""


class ClockSkewError(BitemporalError):
    """The write's system time is not later than the timeline's latest system time."""


class SchemaMismatchError(ModelError):
    """A type in the database's schema isn't one this library could have defined, so no class can be built for it."""


class DestructiveChangeError(BitemporalError):
    """``migrate()`` found schema changes that could invalidate existing data, and wasn't told to make them."""


class ConcurrentWriteError(BitemporalError):
    """TypeDB rejected the commit because a concurrent transaction changed the same data."""
