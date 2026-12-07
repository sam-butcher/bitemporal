import os
import uuid
from datetime import datetime, timezone

import pytest

from bitemporal import FactBase, FixedClock, open_driver

ADDRESS = os.environ.get("BITEMPORAL_TEST_TYPEDB")
USERNAME = os.environ.get("BITEMPORAL_TEST_USERNAME", "admin")
PASSWORD = os.environ.get("BITEMPORAL_TEST_PASSWORD", "password")


def pytest_collection_modifyitems(items):
    for item in items:
        if "integration" in str(item.path):
            item.add_marker(pytest.mark.integration)
            if not ADDRESS:
                item.add_marker(pytest.mark.skip(reason="set BITEMPORAL_TEST_TYPEDB to run integration tests"))


def utc(*args) -> datetime:
    return datetime(*args, tzinfo=timezone.utc)


@pytest.fixture
def clock():
    return FixedClock(utc(2026, 1, 1, 9))


@pytest.fixture
def fact_base(clock):
    """Factory: a migrated fact base on a fresh database, deleted after the test."""
    opened = []

    def make(model, **kwargs):
        fb = FactBase.connect(ADDRESS, database=f"bt_{uuid.uuid4().hex[:12]}", model=model,
                              username=USERNAME, password=PASSWORD, clock=clock, **kwargs)
        opened.append(fb)
        fb.migrate()
        return fb

    yield make
    for fb in opened:
        driver = fb.driver if fb.driver.is_open() else open_driver(ADDRESS, username=USERNAME, password=PASSWORD)
        if driver.databases.contains(fb.database):
            driver.databases.get(fb.database).delete()
        fb.close()
        if driver is not fb.driver:
            driver.close()
