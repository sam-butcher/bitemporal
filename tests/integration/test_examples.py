"""Each example runs, prints the output its README shows, and its README quotes its code accurately."""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from bitemporal import open_driver

from .conftest import ADDRESS, PASSWORD, USERNAME

EXAMPLES = Path(__file__).parents[2] / "examples"


def blocks(markdown: str, language: str) -> list[str]:
    return re.findall(rf"```{language}\n(.*?)```", markdown, re.DOTALL)


def stripped_lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip()]


def quotes(source: str, excerpt: str) -> bool:
    """Whether ``excerpt``'s lines appear together in ``source``, whatever their indentation."""
    lines, source_lines = stripped_lines(excerpt), stripped_lines(source)
    return any(source_lines[i:i + len(lines)] == lines for i in range(len(source_lines)))


@pytest.mark.parametrize(("folder", "script", "database"), [
    ("regulatory-report", "report.py", "regulatory-report-demo"),
    ("agent-decisions", "decisions.py", "agent-decisions-demo"),
])
def test_example(folder, script, database):
    source = (EXAMPLES / folder / script).read_text()
    readme = (EXAMPLES / folder / "README.md").read_text()
    env = {**os.environ, "TYPEDB_ADDRESS": ADDRESS, "TYPEDB_USERNAME": USERNAME, "TYPEDB_PASSWORD": PASSWORD}
    try:
        run = subprocess.run([sys.executable, str(EXAMPLES / folder / script)], env=env, capture_output=True,
                             text=True, timeout=300)
    finally:
        driver = open_driver(ADDRESS, username=USERNAME, password=PASSWORD)
        if driver.databases.contains(database):
            driver.databases.get(database).delete()
        driver.close()
    assert run.returncode == 0, run.stderr
    assert stripped_lines(run.stdout) == stripped_lines("".join(blocks(readme, "text")))
    assert [excerpt for excerpt in blocks(readme, "python") if not quotes(source, excerpt)] == []
