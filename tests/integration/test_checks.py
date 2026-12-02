"""fb.check() and ``bitemporal check``: finding data that raw writes left inconsistent (design §6)."""

import pytest

from bitemporal import Invariant
from bitemporal.cli import PASSWORD_VARIABLE, main

from .conftest import ADDRESS, PASSWORD, USERNAME, utc
from .test_library import MODEL, Employment, Government, Person


@pytest.fixture
def fb(fact_base, clock):
    fb = fact_base(MODEL)
    alex = fb.insert(Person(person_id="P-1", full_name="Alex"))
    uk = fb.insert(Government(gov_id="UK"))
    fb.timeline(Employment, employee=alex).put(employer=uk, daily_rate=1, valid_from=utc(2026, 1, 1))
    return fb


def corrupt(fb):
    """Three raw writes, each breaking one invariant."""
    players = 'match $p isa person, has person-id "P-1"; $g isa government, has gov-id "UK"; insert '
    fb.query(players + """$v isa employment, links (employee: $p, employer: $g), has daily-rate 2.0,
        has valid-from 2026-03-01T00:00:00Z, has system-from 2026-01-02T00:00:00Z;""", mode="write")
    fb.query(players + """$v isa employment, links (employee: $p, employer: $g), has daily-rate 3.0,
        has valid-from 2025-01-01T00:00:00Z, has valid-to 2025-02-01T00:00:00Z,
        has system-from 2026-01-02T00:00:00Z, has system-to 2026-01-02T00:00:00Z;""", mode="write")
    fb.query(players + """$v isa employment, links (employee: $p, employer: $g), has daily-rate 4.0,
        has valid-from 2024-06-01T00:00:00Z, has valid-to 2024-01-01T00:00:00Z,
        has system-from 2026-01-02T00:00:00Z, has system-to 2026-01-03T00:00:00Z;""", mode="write")


def test_a_consistent_database_has_no_violations(fb):
    assert fb.check() == []


def test_each_broken_invariant_is_reported_once(fb):
    corrupt(fb)
    violations = fb.check()
    assert [(v.invariant, v.fact_type, len(v.iids)) for v in violations] == [
        (Invariant.OVERLAP, "employment", 2),
        (Invariant.SYSTEM_INTERVAL, "employment", 1),
        (Invariant.VALID_INTERVAL, "employment", 1),
    ]
    assert str(violations[0]).endswith(": current versions of one timeline overlap in valid time")


def test_the_command_line_reports_violations_and_sets_the_exit_status(fb, monkeypatch, capsys):
    monkeypatch.setenv(PASSWORD_VARIABLE, PASSWORD)
    arguments = ["check", "--address", ADDRESS, "--database", fb.database, "--username", USERNAME]
    assert main(arguments) == 0
    corrupt(fb)
    assert main(arguments) == 1
    output = capsys.readouterr()
    assert len(output.out.splitlines()) == 3 and "3 violation(s)" in output.err


def test_the_command_line_needs_the_password_in_the_environment(fb, monkeypatch, capsys):
    monkeypatch.delenv(PASSWORD_VARIABLE, raising=False)
    assert main(["check", "--address", ADDRESS, "--database", fb.database, "--username", USERNAME]) == 2
    assert PASSWORD_VARIABLE in capsys.readouterr().err
