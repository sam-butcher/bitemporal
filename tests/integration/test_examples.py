"""Each example runs, prints the output its README shows, and its README quotes its code accurately."""

import os
import re
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from bitemporal import open_driver

from .conftest import ADDRESS, PASSWORD, USERNAME

EXAMPLES = Path(__file__).parents[2] / "examples"


def blocks(markdown: str, language: str) -> list[str]:
    return re.findall(rf"```{language}\n(.*?)```", markdown, re.DOTALL)


def lines(text: str) -> list[str]:
    """The non-blank lines, without trailing whitespace."""
    return [line.rstrip() for line in text.splitlines() if line.strip()]


def quotes(source: str, excerpt: str) -> bool:
    """Whether ``excerpt``'s lines appear together in ``source``, whatever their indentation."""
    excerpt_lines = [line.strip() for line in lines(excerpt)]
    source_lines = [line.strip() for line in lines(source)]
    return any(source_lines[i:i + len(excerpt_lines)] == excerpt_lines for i in range(len(source_lines)))


@pytest.fixture
def database():
    """A fresh database name for the example to create, deleted afterwards."""
    name = f"bt_example_{uuid.uuid4().hex[:12]}"
    yield name
    driver = open_driver(ADDRESS, username=USERNAME, password=PASSWORD)
    if driver.databases.contains(name):
        driver.databases.get(name).delete()
    driver.close()


@pytest.mark.parametrize(("folder", "script"), [
    ("regulatory-report", "report.py"),
    ("agent-decisions", "decisions.py"),
])
def test_example(folder, script, database):
    source = (EXAMPLES / folder / script).read_text()
    readme = (EXAMPLES / folder / "README.md").read_text()
    env = {**os.environ, "TYPEDB_ADDRESS": ADDRESS, "TYPEDB_USERNAME": USERNAME, "TYPEDB_PASSWORD": PASSWORD,
           "TYPEDB_DATABASE": database}
    run = subprocess.run([sys.executable, str(EXAMPLES / folder / script)], env=env, capture_output=True,
                         text=True, timeout=300)
    assert run.returncode == 0, run.stderr
    assert lines(run.stdout) == lines("".join(blocks(readme, "text")))
    assert [excerpt for excerpt in blocks(readme, "python") if not quotes(source, excerpt)] == []
