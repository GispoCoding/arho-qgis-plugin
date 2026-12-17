"""Write the secret files of development and tests from `.env` (ADR 0009, "Secrets").

`make dev-secrets` and the test session run this before Compose starts. It does
locally what Ansible does on the server: the code then reads every secret from a file,
in the same way everywhere. Values set in the shell win over `.env`.

Usage: python dev_secrets.py
"""

from __future__ import annotations

import os
from pathlib import Path

import yaml
from dotenv import load_dotenv

from services.secrets_helper import TenantCredentials


def _required(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        msg = f"{name} is not set in .env or in the shell."
        raise SystemExit(msg)
    return value


def _credentials(tenant: str, user: str, password: str) -> str:
    credentials = {tenant: {"user": _required(user), "password": _required(password)}}
    # The file must pass the model that reads it.
    TenantCredentials.model_validate(credentials)
    return yaml.safe_dump(credentials, sort_keys=False)


def dev_secret_files() -> dict[str, str]:
    """The name and contents of each secret file, from the environment."""
    tenant = _required("TENANT_ID")
    return {
        "db-admin.yaml": _credentials(tenant, "DBA_USER", "DBA_USER_PW"),
        "db-su.yaml": _credentials(tenant, "SU_USER", "SU_USER_PW"),
        # The API's temporary login until #709: the DBA login, because the QGIS
        # roles cannot write the jobs schema.
        "api-db.yaml": _credentials(tenant, "DBA_USER", "DBA_USER_PW"),
        # The development database container reads its SU credentials from these two,
        # as plain values.
        "postgres-user": _required("SU_USER") + "\n",
        "postgres-password": _required("SU_USER_PW") + "\n",
        # Optional: without a key, mml_loader fails with an empty key.
        "mml-apikey": os.environ.get("MML_APIKEY", "") + "\n",
        # Optional: without a key, the API does not start, as the Lambda did not.
        "syke-apikey": os.environ.get("SYKE_APIKEY", "") + "\n",
    }


def write_dev_secrets(directory: Path | None = None) -> Path:
    """Write the files into directory, by default SECRETS_DIR. Returns the directory."""
    directory = directory or Path(_required("SECRETS_DIR"))
    directory.mkdir(mode=0o755, parents=True, exist_ok=True)
    for name, contents in dev_secret_files().items():
        path = directory / name
        path.write_text(contents, encoding="utf-8")
        # Readable by the containers' UIDs. The values are for development only.
        path.chmod(0o644)
    return directory


if __name__ == "__main__":
    load_dotenv(Path(__file__).parent / ".env", override=False)
    print(f"Wrote the development secrets into {write_dev_secrets()}/.")  # noqa: T201
