"""Read secrets from files (ADR 0009, "Secrets").

A module of the services package, not a service: every image that reads secrets copies
it in, at the same path as in the repository.

Every secret is a file in one directory: `/run/secrets` in a container, where Compose
mounts the secrets, or the directory that `SECRETS_DIR` names, such as `secrets/` for
the tests that run on the host. Settings that are not secret stay environment
variables.

Errors never include a secret's contents, so they are safe to log.

`python -m services.secrets_helper check` checks the owners and modes of the server's
secret files ("Checking the server"). It reads no secret.
"""

from __future__ import annotations

import argparse
import json
import os
import stat
import sys
from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

import yaml
from pydantic import Field, RootModel, ValidationError

from database.db_helper import UserCredentials

if TYPE_CHECKING:
    from collections.abc import Sequence

DEFAULT_SECRETS_DIR = Path("/run/secrets")

# The tenant_id of the registry (ADR 0003).
TenantId = Annotated[str, Field(pattern=r"^[a-z0-9-]+$")]


class SecretError(Exception):
    """A secret file is missing, empty or not valid."""


class TenantCredentials(RootModel[dict[TenantId, UserCredentials]]):
    """The credentials of one kind, DBA or SU, per tenant."""


def secrets_dir() -> Path:
    """The directory of the secret files: `SECRETS_DIR`, or `/run/secrets`."""
    return Path(os.environ.get("SECRETS_DIR") or DEFAULT_SECRETS_DIR)


def read_secret(name: str, directory: Path | None = None) -> str:
    """Return the contents of the secret file name, without surrounding whitespace."""
    path = (directory or secrets_dir()) / name
    try:
        value = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError as error:
        msg = f"The secret {name} is missing: {path} does not exist."
        raise SecretError(msg) from error
    except PermissionError as error:
        msg = f"The secret {name} cannot be read by UID {os.getuid()}: {path}."
        raise SecretError(msg) from error
    if not value:
        msg = f"The secret {name} is empty: {path}."
        raise SecretError(msg)
    return value


def read_credentials_file(
    name: str, directory: Path | None = None
) -> dict[str, UserCredentials]:
    """Return the credentials per tenant from the YAML secret file name."""
    text = read_secret(name, directory)
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        # The error would quote the file, so it is not chained.
        msg = f"The secret {name} is not valid YAML."
        raise SecretError(msg) from None
    try:
        return TenantCredentials.model_validate(data).root
    except ValidationError as error:
        # Leave out the values, which may be passwords.
        problems = "; ".join(
            f"{'.'.join(str(part) for part in problem['loc']) or 'file'}: "
            f"{problem['msg']}"
            for problem in error.errors(include_input=False, include_url=False)
        )
        msg = f"The secret {name} is not valid: {problems}."
        raise SecretError(msg) from None


def tenant_id() -> str:
    """The tenant whose database the commands work on, until the registry (#711)."""
    tenant = os.environ.get("TENANT_ID")
    if not tenant:
        msg = "TENANT_ID is not set."
        raise SecretError(msg)
    return tenant


def read_credentials(
    name: str, tenant: str | None = None, directory: Path | None = None
) -> UserCredentials:
    """Return the credentials of the tenant, by default TENANT_ID, from the file name."""
    tenant = tenant or tenant_id()
    credentials = read_credentials_file(name, directory)
    if tenant not in credentials:
        msg = f"The secret {name} has no credentials for the tenant {tenant}."
        raise SecretError(msg)
    return credentials[tenant]


def read_dba_credentials(
    tenant: str | None = None, directory: Path | None = None
) -> UserCredentials:
    """The DBA credentials, from db-admin.yaml. On every server."""
    return read_credentials("db-admin.yaml", tenant, directory)


def read_su_credentials(
    tenant: str | None = None, directory: Path | None = None
) -> UserCredentials:
    """The SU credentials, from db-su.yaml. Never on a server: only setup_db reads them."""
    return read_credentials("db-su.yaml", tenant, directory)


def read_mml_apikey(directory: Path | None = None) -> str:
    """The MML API key, from mml-apikey."""
    return read_secret("mml-apikey", directory)


def read_api_db_credentials(
    tenant: str | None = None, directory: Path | None = None
) -> UserCredentials:
    """The API's temporary login, from api-db.yaml, until #709 connects as the user."""
    return read_credentials("api-db.yaml", tenant, directory)


def read_syke_apikey(directory: Path | None = None) -> str:
    """The key of SYKE's public Ryhti API, from syke-apikey."""
    return read_secret("syke-apikey", directory)


def secret_mounts(
    config: dict[str, Any], services: Sequence[str] | None = None
) -> tuple[dict[Path, dict[int, list[str]]], list[str]]:
    """Map each secret file to the UIDs, and their services, that mount it.

    config is the output of `docker compose config --format json`. services limits the
    map to those services. Returns the map and the problems found.
    """
    mounts: dict[Path, dict[int, list[str]]] = defaultdict(lambda: defaultdict(list))
    problems = []
    files = {
        name: secret.get("file") for name, secret in config.get("secrets", {}).items()
    }
    for service_name, service in config.get("services", {}).items():
        if services is not None and service_name not in services:
            continue
        if not service.get("secrets"):
            continue
        user = str(service.get("user", "")).split(":")[0]
        if not user.isdigit():
            problems.append(
                f"The service {service_name} mounts secrets, but its user is not a "
                f"numeric UID: {user or 'not set'}."
            )
            continue
        for secret in service["secrets"]:
            file = files.get(secret["source"])
            if not file:
                problems.append(
                    f"The secret {secret['source']} of the service {service_name} has "
                    "no file."
                )
                continue
            mounts[Path(file)][int(user)].append(service_name)
    for file, uids in mounts.items():
        if len(uids) > 1:
            readers = ", ".join(
                f"{uid} ({', '.join(names)})" for uid, names in sorted(uids.items())
            )
            problems.append(f"{file} is mounted by services of two UIDs: {readers}.")
    return mounts, problems


def check_secret_files(
    config: dict[str, Any], source_dir: Path, *, directory_owner: int = 0
) -> list[str]:
    """Return the problems with the owners and modes of the server's secret files.

    Each secret file that a service mounts must be a regular file in source_dir, owned
    by the UID of its services, mode 0400. source_dir must be owned by
    directory_owner, root on the server, mode 0700. Only owners and modes are read.
    """
    problems = []
    try:
        directory = source_dir.lstat()
    except FileNotFoundError:
        return [f"The source directory {source_dir} does not exist."]
    if not stat.S_ISDIR(directory.st_mode):
        return [f"The source directory {source_dir} is not a directory."]
    if directory.st_uid != directory_owner or stat.S_IMODE(directory.st_mode) != 0o700:
        problems.append(
            f"The source directory {source_dir} must be owned by {directory_owner} with "
            f"mode 0700, not by {directory.st_uid} with mode "
            f"{stat.S_IMODE(directory.st_mode):04o}."
        )

    mounts, mount_problems = secret_mounts(config)
    problems.extend(mount_problems)
    for file, uids in sorted(mounts.items()):
        if file.parent != source_dir:
            problems.append(f"{file} is not in the source directory {source_dir}.")
            continue
        try:
            info = file.lstat()
        except FileNotFoundError:
            problems.append(f"{file} is missing.")
            continue
        if stat.S_ISLNK(info.st_mode):
            problems.append(f"{file} is a link.")
            continue
        if not stat.S_ISREG(info.st_mode):
            problems.append(f"{file} is not a regular file.")
            continue
        if len(uids) == 1:
            (uid,) = uids
            if info.st_uid != uid:
                problems.append(
                    f"{file} must be owned by {uid}, the UID of "
                    f"{', '.join(uids[uid])}, not by {info.st_uid}."
                )
        if stat.S_IMODE(info.st_mode) != 0o400:
            problems.append(
                f"{file} must have mode 0400, not {stat.S_IMODE(info.st_mode):04o}."
            )
    return problems


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="secrets_helper", description="Check the server's secret files."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser(
        "check",
        help="check the owners and modes of the secret files, given "
        "`docker compose config --format json` on standard input",
    )
    check.add_argument(
        "--source-dir",
        type=Path,
        required=True,
        help="the directory of the secret files, as in the Compose file",
    )
    args = parser.parse_args(argv)

    if args.command == "check":
        problems = check_secret_files(json.load(sys.stdin), args.source_dir)
        for problem in problems:
            print(problem, file=sys.stderr)  # noqa: T201
        if problems:
            sys.exit(1)
        print(f"The secret files in {args.source_dir} are in order.")  # noqa: T201


if __name__ == "__main__":
    main()
