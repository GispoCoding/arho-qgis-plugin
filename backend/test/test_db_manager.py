"""The db_manager command line, and how migrate_db picks the direction.

The image runs of setup_db and migrate_db, with and without the SU login, are in
test_services.py.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING
from unittest.mock import Mock

import psycopg
import pytest
from alembic.script import ScriptDirectory
from alembic.util.exc import CommandError

from services.db_manager import db_manager

if TYPE_CHECKING:
    from collections.abc import Generator

    from alembic.config import Config

    from database.db_helper import ConnectionParameters

UNKNOWN_REVISION = "0123456789ab"


@pytest.fixture
def commands(monkeypatch: pytest.MonkeyPatch) -> dict[str, Mock]:
    mocks = {"setup_db": Mock(), "migrate_db": Mock()}
    for name, mock in mocks.items():
        monkeypatch.setattr(db_manager, name, mock)
    return mocks


def test_migrate_db_command_takes_a_version(commands: dict[str, Mock]) -> None:
    db_manager.main(["migrate_db", "--version", "abc123"])

    commands["migrate_db"].assert_called_once_with("abc123")


def test_migrate_db_command_takes_a_relative_version(commands: dict[str, Mock]) -> None:
    db_manager.main(["migrate_db", "--version", "-1"])

    commands["migrate_db"].assert_called_once_with("-1")


def test_migrate_db_command_without_a_version_upgrades_to_head(
    commands: dict[str, Mock],
) -> None:
    db_manager.main(["migrate_db"])

    commands["migrate_db"].assert_called_once_with(None)


@pytest.mark.parametrize("argv", [[], ["drop_db"]])
def test_an_unknown_or_missing_command_exits_with_2(
    commands: dict[str, Mock], argv: list[str]
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        db_manager.main(argv)

    assert exit_info.value.code == 2
    commands["setup_db"].assert_not_called()
    commands["migrate_db"].assert_not_called()


@pytest.fixture(scope="module")
def revisions(alembic_cfg: Config) -> dict[str, str]:
    """A revision in the middle of the history, and the newest one."""
    script = ScriptDirectory.from_config(alembic_cfg)
    newest_first = [revision.revision for revision in script.walk_revisions()]
    return {"middle": newest_first[len(newest_first) // 2], "newest": newest_first[0]}


@pytest.fixture
def alembic_command(monkeypatch: pytest.MonkeyPatch) -> Mock:
    mock = Mock()
    monkeypatch.setattr(db_manager, "command", mock)
    return mock


def at_revision(monkeypatch: pytest.MonkeyPatch, revision: str | None) -> None:
    monkeypatch.setattr(db_manager, "current_revision", Mock(return_value=revision))


@pytest.mark.parametrize(
    ("current", "version", "direction", "to"),
    [
        ("middle", None, "upgrade", "head"),
        (None, None, "upgrade", "head"),
        ("middle", "newest", "upgrade", "newest"),
        (None, "middle", "upgrade", "middle"),
        ("newest", "middle", "downgrade", "middle"),
        ("middle", "base", "downgrade", "base"),
        ("middle", "+1", "upgrade", "+1"),
        ("middle", "-1", "downgrade", "-1"),
        (None, "-1", "downgrade", "-1"),
    ],
)
def test_migrate_db_picks_the_direction_from_the_revisions(  # noqa: PLR0913
    monkeypatch: pytest.MonkeyPatch,
    alembic_command: Mock,
    revisions: dict[str, str],
    current: str | None,
    version: str | None,
    direction: str,
    to: str,
) -> None:
    at_revision(monkeypatch, revisions.get(current) if current else None)

    db_manager.migrate_db(revisions.get(version, version) if version else None)

    other = "downgrade" if direction == "upgrade" else "upgrade"
    getattr(alembic_command, direction).assert_called_once()
    assert getattr(alembic_command, direction).call_args.args[1] == revisions.get(
        to, to
    )
    getattr(alembic_command, other).assert_not_called()


@pytest.mark.parametrize(
    ("current", "version"), [("middle", "middle"), ("newest", "head"), ("newest", None)]
)
def test_migrate_db_to_the_current_revision_does_nothing(
    monkeypatch: pytest.MonkeyPatch,
    alembic_command: Mock,
    revisions: dict[str, str],
    caplog: pytest.LogCaptureFixture,
    current: str,
    version: str | None,
) -> None:
    at_revision(monkeypatch, revisions[current])

    with caplog.at_level(logging.INFO):
        db_manager.migrate_db(revisions.get(version, version) if version else None)

    assert f"already at {revisions[current]}" in caplog.text

    alembic_command.upgrade.assert_not_called()
    alembic_command.downgrade.assert_not_called()


def test_migrate_db_leaves_an_unknown_revision_with_a_warning(
    monkeypatch: pytest.MonkeyPatch,
    alembic_command: Mock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    at_revision(monkeypatch, UNKNOWN_REVISION)

    with caplog.at_level(logging.WARNING):
        db_manager.migrate_db()

    assert UNKNOWN_REVISION in caplog.text
    alembic_command.upgrade.assert_not_called()
    alembic_command.downgrade.assert_not_called()


@pytest.mark.parametrize("version", ["middle", "+1", "-1"])
def test_migrate_db_with_a_version_fails_on_an_unknown_database_revision(
    monkeypatch: pytest.MonkeyPatch,
    alembic_command: Mock,
    revisions: dict[str, str],
    version: str,
) -> None:
    at_revision(monkeypatch, UNKNOWN_REVISION)

    with pytest.raises(CommandError, match=UNKNOWN_REVISION):
        db_manager.migrate_db(revisions.get(version, version))

    alembic_command.upgrade.assert_not_called()
    alembic_command.downgrade.assert_not_called()


def test_migrate_db_fails_on_an_unknown_version(
    monkeypatch: pytest.MonkeyPatch, alembic_command: Mock, revisions: dict[str, str]
) -> None:
    at_revision(monkeypatch, revisions["middle"])

    with pytest.raises(CommandError, match=UNKNOWN_REVISION):
        db_manager.migrate_db(UNKNOWN_REVISION)

    alembic_command.upgrade.assert_not_called()
    alembic_command.downgrade.assert_not_called()


@pytest.fixture
def database_at_an_unknown_revision(
    main_db_params: ConnectionParameters, current_head_version_id: str
) -> Generator[psycopg.Connection]:
    """The session database stamped with a revision from a newer release."""
    with psycopg.connect(**main_db_params, autocommit=True) as conn:
        conn.execute("UPDATE alembic_version SET version_num = %s", (UNKNOWN_REVISION,))
        try:
            yield conn
        finally:
            conn.execute(
                "UPDATE alembic_version SET version_num = %s",
                (current_head_version_id,),
            )


def test_migrate_db_leaves_a_database_from_a_newer_release_as_it_is(
    database_at_an_unknown_revision: psycopg.Connection,
) -> None:
    db_manager.migrate_db()

    assert database_at_an_unknown_revision.execute(
        "SELECT version_num FROM alembic_version"
    ).fetchall() == [(UNKNOWN_REVISION,)]
