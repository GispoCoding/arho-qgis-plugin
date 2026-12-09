"""The db_manager command line.

The image runs of setup_db and migrate_db, with and without the SU login, are in
test_services.py.
"""

from __future__ import annotations

from unittest.mock import Mock

import pytest

from services.db_manager import db_manager


@pytest.fixture
def commands(monkeypatch: pytest.MonkeyPatch) -> dict[str, Mock]:
    mocks = {"setup_db": Mock(), "migrate_db": Mock()}
    for name, mock in mocks.items():
        monkeypatch.setattr(db_manager, name, mock)
    return mocks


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
