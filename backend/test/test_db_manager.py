"""The db_manager command line.

The server has the DBA login but never the SU login (ADR 0005), so migrate_db
must work without SU, and setup_db must stop before it touches a database.
The login tests run python -m services.db_manager in a subprocess, because the
tests import db_manager once, with both logins set.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from services.db_manager import db_manager

BACKEND_DIR = Path(__file__).parents[1]


def run_db_manager(*args: str) -> subprocess.CompletedProcess[str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"SU_USER", "SU_USER_PW"}
    }
    return subprocess.run(  # noqa: S603  # a fixed command, no outside input
        [sys.executable, "-m", "services.db_manager", *args],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_migrate_db_needs_only_the_dba_login() -> None:
    result = run_db_manager("migrate_db")

    assert result.returncode == 0, result.stderr


def test_setup_db_fails_without_the_su_login() -> None:
    result = run_db_manager("setup_db")

    assert result.returncode != 0
    assert "Credentials for user DbUser.SU are not set" in result.stderr


@pytest.fixture
def commands(monkeypatch: pytest.MonkeyPatch) -> dict[str, Mock]:
    mocks = {"setup_db": Mock(), "migrate_db": Mock()}
    for name, mock in mocks.items():
        monkeypatch.setattr(db_manager, name, mock)
    return mocks


def test_setup_db_command(commands: dict[str, Mock]) -> None:
    db_manager.main(["setup_db"])

    commands["setup_db"].assert_called_once_with()
    commands["migrate_db"].assert_not_called()


def test_migrate_db_command_migrates_to_head(commands: dict[str, Mock]) -> None:
    db_manager.main(["migrate_db"])

    commands["migrate_db"].assert_called_once_with("head")
    commands["setup_db"].assert_not_called()


def test_migrate_db_command_takes_a_version(commands: dict[str, Mock]) -> None:
    db_manager.main(["migrate_db", "--version", "abc123"])

    commands["migrate_db"].assert_called_once_with("abc123")


@pytest.mark.parametrize("argv", [[], ["drop_db"]])
def test_an_unknown_or_missing_command_exits_with_2(
    commands: dict[str, Mock], argv: list[str]
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        db_manager.main(argv)

    assert exit_info.value.code == 2
    commands["setup_db"].assert_not_called()
    commands["migrate_db"].assert_not_called()
