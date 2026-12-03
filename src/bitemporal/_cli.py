"""The ``bitemporal`` command line. ``bitemporal check`` reports invariant violations, for CI and scheduled jobs.

The password is read from the ``BITEMPORAL_PASSWORD`` environment variable, so it never appears in a
process listing or shell history. Exit status: 0 when the database is clean, 1 when there are
violations, 2 for usage errors.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence

from ._checks import check_database
from ._fact_base import open_driver

PASSWORD_VARIABLE = "BITEMPORAL_PASSWORD"


def main(argv: Sequence[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    password = os.environ.get(PASSWORD_VARIABLE)
    if password is None:
        print(f"bitemporal: set {PASSWORD_VARIABLE} to the user's password", file=sys.stderr)
        return 2
    return _check(arguments, password)


def _check(arguments: argparse.Namespace, password: str) -> int:
    driver = open_driver(arguments.address, username=arguments.username, password=password, tls=arguments.tls)
    try:
        violations = check_database(driver, arguments.database)
    finally:
        driver.close()
    for violation in violations:
        print(violation)
    print(f"{len(violations)} violation(s) in {arguments.database}", file=sys.stderr)
    return 1 if violations else 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bitemporal")
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check", help="report violations of the bitemporal invariants")
    check.add_argument("--address", required=True, help="TypeDB server address, e.g. localhost:1729")
    check.add_argument("--database", required=True)
    check.add_argument("--username", required=True)
    check.add_argument("--tls", action="store_true", help="encrypt the connection and check the certificate")
    return parser


if __name__ == "__main__":
    sys.exit(main())
