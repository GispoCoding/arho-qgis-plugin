from __future__ import annotations

import io
import json
import os
from typing import TYPE_CHECKING, Any

import pytest

from database.db_helper import UserCredentials
from services.secrets_helper import (
    SecretError,
    check_secret_files,
    main,
    read_api_db_credentials,
    read_dba_credentials,
    read_mml_apikey,
    read_su_credentials,
    read_syke_apikey,
    secrets_dir,
)

if TYPE_CHECKING:
    from pathlib import Path

CREDENTIALS = """
dev:
  user: arho_dba
  password: "p: w#1"
other-city:
  user: other_dba
  password: other
"""


def test_secrets_dir_defaults_to_run_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SECRETS_DIR", raising=False)

    assert str(secrets_dir()) == "/run/secrets"


def test_secrets_dir_from_the_setting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))

    assert secrets_dir() == tmp_path


def test_read_mml_apikey_strips_the_value(tmp_path: Path) -> None:
    (tmp_path / "mml-apikey").write_text("  key-1\n", encoding="utf-8")

    assert read_mml_apikey(tmp_path) == "key-1"


def test_read_mml_apikey_fails_on_a_missing_file(tmp_path: Path) -> None:
    with pytest.raises(SecretError, match="The secret mml-apikey is missing"):
        read_mml_apikey(tmp_path)


@pytest.mark.skipif(os.getuid() == 0, reason="root reads any file")
def test_read_mml_apikey_fails_on_a_file_it_cannot_read(tmp_path: Path) -> None:
    (tmp_path / "mml-apikey").write_text("key-1\n", encoding="utf-8")
    (tmp_path / "mml-apikey").chmod(0)

    with pytest.raises(
        SecretError, match="The secret mml-apikey cannot be read by UID"
    ):
        read_mml_apikey(tmp_path)


def test_read_mml_apikey_fails_on_an_empty_file(tmp_path: Path) -> None:
    (tmp_path / "mml-apikey").write_text("\n", encoding="utf-8")

    with pytest.raises(SecretError, match="The secret mml-apikey is empty"):
        read_mml_apikey(tmp_path)


def test_read_dba_credentials_of_the_tenant(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("TENANT_ID", "dev")
    (tmp_path / "db-admin.yaml").write_text(CREDENTIALS, encoding="utf-8")

    assert read_dba_credentials(directory=tmp_path) == UserCredentials(
        user="arho_dba", password="p: w#1"
    )
    assert read_dba_credentials("other-city", tmp_path).user == "other_dba"


def test_read_api_db_credentials_from_its_own_file(tmp_path: Path) -> None:
    (tmp_path / "api-db.yaml").write_text(CREDENTIALS, encoding="utf-8")

    assert read_api_db_credentials("dev", tmp_path).user == "arho_dba"


def test_credentials_never_show_the_password_in_repr_or_str(tmp_path: Path) -> None:
    (tmp_path / "db-admin.yaml").write_text(CREDENTIALS, encoding="utf-8")

    credentials = read_dba_credentials("dev", tmp_path)

    assert credentials.password == "p: w#1"  # noqa: S105
    assert "p: w#1" not in repr(credentials)
    assert "p: w#1" not in str(credentials)


def test_read_syke_apikey_strips_the_value(tmp_path: Path) -> None:
    (tmp_path / "syke-apikey").write_text("  key-2\n", encoding="utf-8")

    assert read_syke_apikey(tmp_path) == "key-2"


def test_read_credentials_fails_without_the_tenant(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("TENANT_ID", "missing")
    (tmp_path / "db-admin.yaml").write_text(CREDENTIALS, encoding="utf-8")

    with pytest.raises(SecretError, match="has no credentials for the tenant missing"):
        read_dba_credentials(directory=tmp_path)


def test_read_credentials_fails_without_tenant_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("TENANT_ID", raising=False)
    (tmp_path / "db-admin.yaml").write_text(CREDENTIALS, encoding="utf-8")

    with pytest.raises(SecretError, match="TENANT_ID is not set"):
        read_dba_credentials(directory=tmp_path)


def test_read_su_credentials_fails_without_its_file(tmp_path: Path) -> None:
    with pytest.raises(SecretError, match=r"The secret db-su\.yaml is missing"):
        read_su_credentials("dev", tmp_path)


@pytest.mark.parametrize(
    ("contents", "problem"),
    [
        ("dev: {user: a, password: b, port: 5432}", "dev.port: Extra inputs"),
        ("dev: {user: a}", "dev.password: Field required"),
        ("dev: {user: a, password: ''}", "dev.password: String should have"),
        ("Dev_City: {user: a, password: b}", "Dev_City.[key]: String should match"),
        ("- dev", "file: Input should be a valid dictionary"),
    ],
)
def test_read_credentials_fails_on_an_invalid_file(
    tmp_path: Path, contents: str, problem: str
) -> None:
    (tmp_path / "db-admin.yaml").write_text(contents, encoding="utf-8")

    with pytest.raises(SecretError, match="is not valid") as error:
        read_dba_credentials("dev", tmp_path)

    assert problem in str(error.value)


@pytest.mark.parametrize(
    "contents",
    [
        "dev: {user: a, password: hunter2, extra: hunter3}",
        "dev: {user: a, password: hunter2}\n'bad: [hunter4",
    ],
)
def test_read_credentials_never_shows_a_password(tmp_path: Path, contents: str) -> None:
    (tmp_path / "db-admin.yaml").write_text(contents, encoding="utf-8")

    with pytest.raises(SecretError) as error:
        read_dba_credentials("dev", tmp_path)

    assert "hunter" not in str(error.value)
    assert error.value.__cause__ is None


# The secrets check ("Checking the server"). The tests cannot give files to other users,
# so the files and the directory belong to the user who runs the tests, and the
# services run as that user.
UID = os.getuid()


def compose_config(
    source_dir: Path, services: dict[str, tuple[str | None, list[str]]]
) -> dict[str, Any]:
    """A `docker compose config` with the given services: (user, secret names)."""
    names = {name for _, secrets in services.values() for name in secrets}
    return {
        "secrets": {name: {"file": str(source_dir / name)} for name in names},
        "services": {
            service: {
                **({"user": user} if user is not None else {}),
                "secrets": [{"source": name} for name in secrets],
            }
            for service, (user, secrets) in services.items()
        },
    }


@pytest.fixture
def source_dir(tmp_path: Path) -> Path:
    """A source directory as on the server, owned by the test user."""
    directory = tmp_path / "secrets"
    directory.mkdir(mode=0o700)
    for name in ("db-admin.yaml", "mml-apikey"):
        (directory / name).write_text("x\n", encoding="utf-8")
        (directory / name).chmod(0o400)
    return directory


def management(source_dir: Path) -> dict[str, Any]:
    return compose_config(
        source_dir,
        {
            "db_manager": (f"{UID}:{UID}", ["db-admin.yaml"]),
            "mml_loader": (str(UID), ["db-admin.yaml", "mml-apikey"]),
            "db": (None, []),
        },
    )


def test_check_accepts_the_server_layout(source_dir: Path) -> None:
    assert (
        check_secret_files(management(source_dir), source_dir, directory_owner=UID)
        == []
    )


def test_check_wants_a_private_source_directory(source_dir: Path) -> None:
    source_dir.chmod(0o755)

    assert check_secret_files(
        management(source_dir), source_dir, directory_owner=UID
    ) == [
        f"The source directory {source_dir} must be owned by {UID} with mode 0700, "
        f"not by {UID} with mode 0755."
    ]


def test_check_wants_root_as_the_owner_of_the_directory(source_dir: Path) -> None:
    problems = check_secret_files(management(source_dir), source_dir)

    assert problems == [
        f"The source directory {source_dir} must be owned by 0 with mode 0700, "
        f"not by {UID} with mode 0700."
    ]


def test_check_finds_a_missing_file(source_dir: Path) -> None:
    (source_dir / "mml-apikey").unlink()

    assert check_secret_files(
        management(source_dir), source_dir, directory_owner=UID
    ) == [f"{source_dir / 'mml-apikey'} is missing."]


def test_check_finds_a_link(source_dir: Path) -> None:
    (source_dir / "mml-apikey").unlink()
    (source_dir / "mml-apikey").symlink_to(source_dir / "db-admin.yaml")

    assert check_secret_files(
        management(source_dir), source_dir, directory_owner=UID
    ) == [f"{source_dir / 'mml-apikey'} is a link."]


def test_check_finds_a_wrong_mode(source_dir: Path) -> None:
    (source_dir / "mml-apikey").chmod(0o444)

    assert check_secret_files(
        management(source_dir), source_dir, directory_owner=UID
    ) == [f"{source_dir / 'mml-apikey'} must have mode 0400, not 0444."]


def test_check_finds_a_wrong_owner(source_dir: Path) -> None:
    config = compose_config(source_dir, {"api": ("10002:10002", ["mml-apikey"])})

    assert check_secret_files(config, source_dir, directory_owner=UID) == [
        f"{source_dir / 'mml-apikey'} must be owned by 10002, the UID of api, "
        f"not by {UID}."
    ]


def test_check_finds_a_file_of_two_uids(source_dir: Path) -> None:
    config = compose_config(
        source_dir,
        {
            "db_manager": (str(UID), ["db-admin.yaml"]),
            "api": ("10002", ["db-admin.yaml"]),
        },
    )

    assert check_secret_files(config, source_dir, directory_owner=UID) == [
        f"{source_dir / 'db-admin.yaml'} is mounted by services of two UIDs: "
        + ", ".join(
            f"{uid} ({service})"
            for uid, service in sorted([(UID, "db_manager"), (10002, "api")])
        )
        + "."
    ]


def test_check_wants_a_numeric_user(source_dir: Path) -> None:
    config = compose_config(
        source_dir, {"db": (None, ["db-admin.yaml"]), "api": ("arho", ["mml-apikey"])}
    )

    assert check_secret_files(config, source_dir, directory_owner=UID) == [
        "The service db mounts secrets, but its user is not a numeric UID: not set.",
        "The service api mounts secrets, but its user is not a numeric UID: arho.",
    ]


def test_check_wants_the_files_in_the_source_directory(
    source_dir: Path, tmp_path: Path
) -> None:
    config = compose_config(tmp_path, {"db_manager": (str(UID), ["db-admin.yaml"])})

    assert check_secret_files(config, source_dir, directory_owner=UID) == [
        f"{tmp_path / 'db-admin.yaml'} is not in the source directory {source_dir}."
    ]


def test_check_command_fails_on_a_problem(
    source_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(management(source_dir))))

    with pytest.raises(SystemExit) as exit_info:
        main(["check", "--source-dir", str(source_dir)])

    assert exit_info.value.code == 1
    assert "must be owned by 0 with mode 0700" in capsys.readouterr().err
