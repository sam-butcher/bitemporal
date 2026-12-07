"""Every code example in docs/, run against a real database.

Each page's ``python`` blocks run in order, in one namespace. The examples use placeholders (the server's
address, a password, dates such as ``jan1``), which the test fills in. Where an example states its result in
a comment, the test turns that line into an assertion, so the docs can't drift from the code.
"""

import os
import re
import shlex
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from bitemporal import FactBase, FixedClock, Model, open_driver
from bitemporal._schema import full_schema
from bitemporal._schema.definitions import parse_schema

from .conftest import ADDRESS, PASSWORD, USERNAME, utc

DOCS = Path(__file__).parents[2] / "docs"


def blocks(page: str, language: str = "python") -> list[str]:
    return re.findall(rf"```{language}\n(.*?)```", (DOCS / page).read_text(), re.S)


def connected(code: str, database: str) -> str:
    """The example, pointed at the test server and database."""
    return (code.replace('"localhost:1729"', repr(ADDRESS)).replace('password="..."', f"password={PASSWORD!r}")
            .replace('username="admin"', f"username={USERNAME!r}").replace('"payroll"', repr(database)))


def asserting(code: str, expression: str, expected: str) -> str:
    """Turn the line that evaluates ``expression`` (with a comment giving its result) into an assertion."""
    lines = code.splitlines()
    for i, line in enumerate(lines):
        if line.strip().startswith(expression):
            indent = line[:len(line) - len(line.lstrip())]
            lines[i] = f"{indent}assert ({expression}) == {expected}, {expression!r}"
            return "\n".join(lines) + "\n"
    raise AssertionError(f"the docs no longer contain {expression!r}")


def after(code: str, line_start: str, check: str) -> str:
    """Run ``check`` straight after the line that starts with ``line_start``."""
    lines = code.splitlines()
    for i, line in enumerate(lines):
        if line.strip().startswith(line_start):
            indent = line[:len(line) - len(line.lstrip())]
            lines.insert(i + 1, indent + check)
            return "\n".join(lines) + "\n"
    raise AssertionError(f"the docs no longer contain {line_start!r}")


def connect(database: str, model: list, **kwargs) -> FactBase:
    return FactBase.connect(ADDRESS, database=database, model=model, username=USERNAME, password=PASSWORD, **kwargs)


def run(code: str, namespace: dict, page: str) -> None:
    exec(compile(code, str(DOCS / page), "exec"), namespace)


@pytest.fixture
def database():
    """A fresh database name, deleted after the test."""
    name = f"bt_docs_{uuid.uuid4().hex[:10]}"
    yield name
    driver = open_driver(ADDRESS, username=USERNAME, password=PASSWORD)
    if driver.databases.contains(name):
        driver.databases.get(name).delete()
    driver.close()


DATES = """
from datetime import datetime, timedelta, timezone
def utc(*args):
    return datetime(*args, tzinfo=timezone.utc)
jan1, feb15, mar1, mar15, apr1, jun1, sep1 = (utc(2026, m, d) for m, d in
                                              [(1, 1), (2, 15), (3, 1), (3, 15), (4, 1), (6, 1), (9, 1)])
mar20, mar25 = utc(2026, 3, 20), utc(2026, 3, 25)
mar20_noon, mar25_noon = utc(2026, 3, 20, 12), utc(2026, 3, 25, 12)
payday, payroll_run = mar25, mar25_noon
"""


def modelling_namespace() -> dict:
    """The model that modelling.md declares, which the other pages' examples use."""
    namespace: dict = {}
    run("from bitemporal import *", namespace, "a reader's imports")
    run(blocks("modelling.md")[0], namespace, "modelling.md")
    run(DATES, namespace, "dates")
    return namespace


# ------------------------------------------------------------------------------------------------ README.md

def test_the_overview(database):
    [example] = blocks("README.md")
    code = asserting(connected(example, database), "emp.get(valid_at=utc(2026, 2, 25)).daily_rate", "211.0")
    code = after(code, "emp.audit()", "assert len(emp.audit()) == 3 and len(emp.history()) == 2")
    run(code, {}, "README.md")


def test_the_repository_readme(database):
    [example] = blocks("../README.md")
    code = after(connected(example, database), "fb.update(",
                 'assert fb.load(alex).full_name == "Alex Smyth"')
    code = after(code, "emp.get(valid_at=utc(2026, 2, 25))  ",
                 "assert emp.get(valid_at=utc(2026, 2, 25)).daily_rate == 211")
    code = after(code, "emp.get(valid_at=utc(2026, 2, 25), known_at",
                 "assert emp.get(valid_at=utc(2026, 2, 25), known_at=first.at).daily_rate == 100")
    run(code, {}, "../README.md")


# ------------------------------------------------------------------------------------------------ modelling.md

def test_modelling(database):
    _, instance_block = blocks("modelling.md")
    namespace = modelling_namespace()
    Employment, Person, Company = namespace["Employment"], namespace["Person"], namespace["Company"]
    assert Person(person_id="P-1", full_name="A").emails == ()
    assert Person(person_id="P-1", full_name="A").nickname is None
    assert Employment.fields()["daily_rate"].label == "day-rate"
    run(f"made = {instance_block.strip()}", namespace, "modelling.md")
    assert namespace["made"].manager is None and namespace["made"].skills == ()

    # The examples in the text.
    from bitemporal import Fact, Model, Subject
    class Job(Fact, label="job"):
        holder: Subject[Person]
    assert Job.typeql_label == "job"
    assert set(Model([Employment, Company]).entities) == {"person", "organisation", "company"}
    assert Person.ref("P-1001").key == "P-1001"
    assert set(namespace["made"].identity()) == {"employee"}


def test_the_generated_schema_matches_the_overview_model(database):
    namespace: dict = {}
    run(connected(blocks("README.md")[0], database).split("with FactBase")[0], namespace, "README.md")
    [documented] = blocks("modelling.md", "typeql")
    documented = "\n".join(re.sub(r"#.*", "", line) for line in documented.splitlines() if line.strip() != "...")
    generated = parse_schema(full_schema(Model([namespace["Employment"]]))).types
    for label, definition in parse_schema(documented).types.items():
        assert definition == generated[label], label


def test_types_from_an_existing_schema(database):
    namespace = modelling_namespace()
    with connect(database, [namespace["Employment"], namespace["Company"]]) as fb:
        fb.migrate()
        alex = fb.insert(namespace["Person"](person_id="P-1001", full_name="Alex"))
        fb.timeline(namespace["Employment"], employee=alex).put(
            employer=fb.insert(namespace["Company"](name="Acme")), daily_rate=1.0, valid_from=utc(2026, 1, 1))
    with connect(database, []) as fb:
        from bitemporal import Fact
        assert Fact.from_schema(fb, "employment").typeql_label == "employment"
        person = fb.model.entity_type("person")
        # A built class's fields are named after their labels: daily_rate's label is day-rate.
        assert fb.get("employment", employee=person.ref("P-1001"), valid_at=utc(2026, 2, 1)).day_rate == 1.0


# ------------------------------------------------------------------------------------------------ fact-bases.md

def test_fact_bases(database):
    connecting, shared, migrate, entities = blocks("fact-bases.md")
    namespace = modelling_namespace()
    run(connected(connecting, database), namespace, "fact-bases.md")
    run(connected(shared, database), namespace, "fact-bases.md")
    fb = connect(database, [namespace["Employment"], namespace["Company"]])
    namespace["fb"] = fb
    try:
        code = after(migrate, "fb.migrate()", "assert fb.driver.databases.contains(fb.database)")
        code = after(code, "fb.migrate(dry_run=True)", "assert fb.migrate(dry_run=True) == []")
        run(code, namespace, "fact-bases.md")
        code = after(entities, "alex = fb.insert(", 'assert alex == Person.ref("P-1001")')
        code = after(code, "fb.load(alex)",
                     'assert fb.load(alex) == Person(person_id="P-1001", full_name="Alex Smyth")')
        run(code, namespace, "fact-bases.md")
    finally:
        fb.close()


def test_the_check_command(database):
    namespace = modelling_namespace()
    connect(database, [namespace["Employment"], namespace["Company"]]).migrate()
    [command] = blocks("fact-bases.md", "sh")
    command = command.replace(" [--tls]", "").replace("localhost:1729", ADDRESS).replace("payroll", database)
    command = command.replace("--username admin", f"--username {USERNAME}")
    assignment, *arguments = shlex.split(command)
    variable, _ = assignment.split("=")
    executable = Path(sys.executable).parent / arguments[0]
    result = subprocess.run([str(executable), *arguments[1:]], env={**os.environ, variable: PASSWORD},
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert f"0 violation(s) in {database}" in result.stderr


# ------------------------------------------------------------------------------------------------ writing.md

def test_writing(database):
    handle, four_writes, interval_ends, clearing, transaction = blocks("writing.md")
    namespace = modelling_namespace()
    Person, Company, Employment = namespace["Person"], namespace["Company"], namespace["Employment"]
    fb = connect(database, [Employment, Company])
    fb.migrate()
    namespace.update(fb=fb, alex=fb.insert(Person(person_id="P-1001", full_name="Alex")),
                     acme=fb.insert(Company(name="Acme")))
    try:
        run(handle, namespace, "writing.md")
        run(four_writes, namespace, "writing.md")
        assert [(v.valid.start, v.valid.end, v.daily_rate) for v in namespace["emp"].history()] == [
            (utc(2026, 1, 1), utc(2026, 2, 15), 100.0), (utc(2026, 2, 15), utc(2026, 3, 1), 211.0),
            (utc(2026, 4, 1), utc(2026, 9, 1), 211.0)]

        namespace["emp"] = fb.timeline(Employment, employee=fb.insert(Person(person_id="P-2", full_name="Bo")))
        def last_period(expected):
            return f"assert [(v.valid.start, v.valid.end) for v in emp.history()][-1] == {expected}"
        code = after(interval_ends, "emp.put(", last_period("(jan1, None)"))
        code = after(code, "emp.patch(daily_rate=250.0", last_period("(mar1, None)"))
        code = after(code, "emp.patch(daily_rate=211.0, valid_from=feb15)",
                     "assert emp.get(valid_at=feb15).valid.end == mar1 and emp.get(valid_at=mar1).daily_rate == 250")
        code = after(code, "emp.patch(daily_rate=211.0, valid_from=feb15, valid_to=None)",
                     "assert emp.get(valid_at=mar1).daily_rate == 211")
        run(code, namespace, "writing.md")

        namespace.update(UNSET=__import__("bitemporal").UNSET, Add=__import__("bitemporal").Add,
                         Remove=__import__("bitemporal").Remove)
        namespace["emp"].patch(manager=namespace["alex"], valid_from=utc(2026, 1, 1), valid_to=None)
        run(clearing, namespace, "writing.md")
        latest = namespace["emp"].get(valid_at=utc(2026, 6, 1))
        assert (latest.manager, latest.skills) == (None, ("go", "rust"))

        run(transaction, namespace, "writing.md")
        assert fb.get(Employment, employee=Person.ref("P-1002"), valid_at=utc(2026, 1, 2)).daily_rate == 300.0
        assert fb.get(Employment, employee=namespace["alex"], valid_at=utc(2026, 9, 1)) is None
    finally:
        fb.close()


# ------------------------------------------------------------------------------------------------ reading.md

def test_reading(database):
    one_timeline, cover_example, across, snapshot, diff_loop = blocks("reading.md")
    namespace = modelling_namespace()
    run("""
from bitemporal import Entity, F, Fact, Interval, Key, Subject
class Consumer(Entity):
    consumer_id: Key[str]
class Cover(Fact):
    consumer: Subject[Consumer]
    cover_type: str
""", namespace, "setup")
    Person, Company, Employment = namespace["Person"], namespace["Company"], namespace["Employment"]
    clock = FixedClock(utc(2026, 1, 1))
    fb = connect(database, [Employment, Company, namespace["Cover"]], clock=clock)
    fb.migrate()
    try:
        alex = fb.insert(Person(person_id="P-1001", full_name="Alex"))
        acme, globex = fb.insert(Company(name="Acme")), fb.insert(Company(name="Globex"))
        emp = fb.timeline(Employment, employee=alex)
        emp.put(employer=acme, daily_rate=100.0, valid_from=utc(2026, 1, 1))
        clock.set(utc(2026, 3, 15))
        emp.patch(daily_rate=211.0, valid_from=utc(2026, 2, 15), skills=["rust"])
        clock.set(utc(2026, 4, 1))
        emp.patch(employer=globex, daily_rate=250.0, valid_from=utc(2026, 3, 1))
        namespace.update(fb=fb, alex=alex, acme=acme)

        code = after(one_timeline, "emp.get(valid_at=mar20)", "assert emp.get(valid_at=mar20).daily_rate == 250")
        code = after(code, "emp.get(valid_at=mar20, known_at=mar20_noon)",
                     "assert emp.get(valid_at=mar20, known_at=mar20_noon).daily_rate == 211")
        code = after(code, "emp.believed_since(valid_at=mar20)", "assert emp.believed_since(valid_at=mar20) == apr1")
        run(code, namespace, "reading.md")

        jay = fb.insert(namespace["Consumer"](consumer_id="RJ29sUU"))
        cover = fb.timeline(namespace["Cover"], consumer=jay)
        for kind, start, end in [("Promotional", (2111, 6, 3), (2112, 6, 3)), ("Full", (2112, 12, 3), (2113, 12, 3)),
                                 ("Full", (2113, 12, 3), None)]:
            cover.put(cover_type=kind, valid_from=utc(*start), valid_to=end and utc(*end))
            clock.advance(__import__("datetime").timedelta(seconds=1))
        namespace["jay"] = jay
        code = after(cover_example, "cover.gaps(",
                     "assert cover.gaps(within=Interval(utc(2112, 1, 1), utc(2113, 1, 1))) == "
                     "[Interval(utc(2112, 6, 3), utc(2112, 12, 3))]")
        code = after(code, "[p for p in cover.coalesced()",
                     "assert [(p.cover_type, p.valid) for p in cover.coalesced() if p.cover_type == 'Full'] == "
                     "[('Full', Interval(utc(2112, 12, 3)))]")
        run(code, namespace, "reading.md")

        code = after(across, "fb.find(Employment, employer=acme, valid_at=mar25)",
                     "assert fb.find(Employment, employer=acme, valid_at=mar25) == []")
        code = after(code, "fb.diff(",
                     "assert len(fb.diff(Employment, valid_at=mar25, known_at=(mar25_noon, None))) == 1")
        code = after(code, "fb.changes(system_at=mar15)", "assert len(fb.changes(system_at=mar15).asserted) == 2")
        code = after(code, "fb.revisions(since=mar1, until=apr1)",
                     "assert [r.at for r in fb.revisions(since=mar1, until=apr1)] == [mar15]")
        run(code, namespace, "reading.md")

        # The find examples in the text.
        F = namespace["F"]
        assert len(fb.find(Employment, where=(F.daily_rate > 200) & (F.daily_rate < 300),
                           valid_at=utc(2026, 3, 20))) == 1
        assert len(fb.find(Employment, skills="rust", valid_at=utc(2026, 3, 20))) == 1
        assert len(fb.find(Employment, match='$f links (employer: $c); $c has name "Acme";',
                           valid_at=utc(2026, 2, 20))) == 1
        assert len(fb.find("employment", valid_at=utc(2026, 3, 20))) == 1

        code = after(snapshot, "snap.get(", "assert snap.get(Employment, employee=alex).daily_rate == 211")
        code = after(code, "snap.find(",
                     "assert len(snap.find(Employment, employer=acme, where=F.daily_rate > 200)) == 1")
        run(code, namespace, "reading.md")
        run(diff_loop, namespace, "reading.md")
    finally:
        fb.close()


# ------------------------------------------------------------------------------------------------ typeql.md

def test_accessing_typeql(database):
    match_example, fragments, raw = blocks("typeql.md")
    namespace = modelling_namespace()
    Person, Company, Employment = namespace["Person"], namespace["Company"], namespace["Employment"]
    fb = connect(database, [Employment, Company])
    fb.migrate()
    try:
        alex = fb.insert(Person(person_id="P-1001", full_name="Alex"))
        fb.timeline(Employment, employee=alex).put(employer=fb.insert(Company(name="Acme")), daily_rate=1.0,
                                                   valid_from=utc(2026, 1, 1))
        namespace["fb"] = fb
        run(after(match_example, "fb.find(", "assert len(fb.find(Employment, match='$f links (employer: $c); "
                  "$c has name \"Acme\";', valid_at=mar25)) == 1"), namespace, "typeql.md")

        run("from decimal import Decimal", namespace, "setup")
        code = fragments
        for line in [line for line in fragments.splitlines() if line.startswith("# '")]:
            code = code.replace(line, "")
        code = asserting(code, 'Employment.tql.holds_at("$e", mar25)',
                         repr("$e isa employment; true == holds-at($e, 2026-03-25T00:00:00Z);"))
        code = asserting(code, 'Employment.tql.holds_as_of("$e", mar25, mar25_noon)', repr(
            "$e isa employment; true == holds-as-of($e, 2026-03-25T00:00:00Z, 2026-03-25T12:00:00Z);"))
        code = asserting(code, 'tql.literal(Decimal("12.50"))', repr("12.50dec"))
        run(code, namespace, "typeql.md")

        insert = 'insert $p isa person, has person-id "P-9", has full-name "Raw";'
        code = raw.replace('fb.query("insert ...", mode="write")', f"fb.query({insert!r}, mode='write')")
        code = after(code, "fb.query('match", "assert len(fb.query('match $e isa person, has full-name $n; "
                     "fetch { \"name\": $n };')) == 1")
        code = after(code, "fb.query('insert", 'assert fb.load(Person.ref("P-9")).full_name == "Raw"')
        run(code, namespace, "typeql.md")
        assert fb.check() == []
    finally:
        fb.close()
