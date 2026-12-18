"""Write the secret files of development and tests from `.env` (ADR 0009, "Secrets").

`make dev-secrets` and the test session run this before Compose starts. It does
locally what Ansible does on the server: the code then reads every secret from a file,
in the same way everywhere. Values set in the shell win over `.env`.

The local registry has the two tenants of LOCAL_TENANTS, each on its own database
container (#709): a call for one tenant must reach that tenant's database only. It is
written rendered, as the API reads it; the tests build the same registry with the
addresses that the host sees.

Usage: python dev_secrets.py
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import yaml
from dotenv import load_dotenv

from services.secrets_helper import TenantCredentials
from services.tenants_helper import REGISTRY_FILE, SourceRegistry, dump_registry, render


@dataclass(frozen=True)
class LocalTenant:
    """A local tenant: its database container and the variables of `.env` it reads."""

    # The tenant id: the value of id_variable, or the fixed id.
    id_variable: str | None
    fixed_id: str | None
    # Its database service in docker-compose.dev.yml.
    container: str
    # The port at which the host reaches the container, and the default of the same
    # variable in docker-compose.dev.yml; None means that the variable is required.
    port_variable: str
    default_port: int | None
    # Its tenant secret: a fixed development value of at least 32 characters, as the
    # model requires.
    secret: str

    def tenant_id(self) -> str:
        return _required(self.id_variable) if self.id_variable else str(self.fixed_id)

    def host_port(self) -> int:
        value = os.environ.get(self.port_variable)
        if not value and self.default_port is not None:
            return self.default_port
        return int(_required(self.port_variable))


# The two local tenants and the variables of .env (and .env.test) that each reads.
# The first is the tenant of main_db_params and the other fixtures of test/conftest.py:
# the same TENANT_ID, DB_INSTANCE_PORT and db container. Both share DB_INSTANCE_ADDRESS,
# the host side of both containers, and DB_MAIN_NAME.
LOCAL_TENANTS = [
    LocalTenant(
        id_variable="TENANT_ID",
        fixed_id=None,
        container="db",
        port_variable="DB_INSTANCE_PORT",
        default_port=None,
        secret="development-tenant-secret-of-dev-only",
    ),
    LocalTenant(
        id_variable=None,
        fixed_id="other",
        container="db_other",
        port_variable="DB_OTHER_PORT",
        default_port=5435,
        secret="development-tenant-secret-of-other-only",
    ),
]
# The port of each container inside the Compose network.
CONTAINER_PORT = 5432


def _required(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        msg = f"{name} is not set in .env or in the shell."
        raise SystemExit(msg)
    return value


def _credentials(tenants: list[str], user: str, password: str) -> str:
    # Both local containers have the same logins.
    login = {"user": _required(user), "password": _required(password)}
    credentials = dict.fromkeys(tenants, login)
    # The file must pass the model that reads it.
    TenantCredentials.model_validate(credentials)
    return yaml.safe_dump(credentials, sort_keys=False)


def local_tenant_ids() -> list[str]:
    """The ids of the local tenants, in the order of LOCAL_TENANTS."""
    return [tenant.tenant_id() for tenant in LOCAL_TENANTS]


def container_addresses() -> dict[str, tuple[str, int]]:
    """The databases as the containers reach them: their Compose service names."""
    return {t.tenant_id(): (t.container, CONTAINER_PORT) for t in LOCAL_TENANTS}


def host_addresses() -> dict[str, tuple[str, int]]:
    """The databases as the host reaches them: DB_INSTANCE_ADDRESS and their ports."""
    host = _required("DB_INSTANCE_ADDRESS")
    return {t.tenant_id(): (host, t.host_port()) for t in LOCAL_TENANTS}


def local_registry(addresses: dict[str, tuple[str, int]]) -> SourceRegistry:
    """The local registry, with each tenant's database at addresses[tenant_id].

    The API container reaches the databases at container_addresses(); the tests on the
    host, at host_addresses().
    """
    database_name = _required("DB_MAIN_NAME")
    tenants = []
    for local in LOCAL_TENANTS:
        tenant_id = local.tenant_id()
        host, port = addresses[tenant_id]
        tenants.append(
            {
                "tenant_id": tenant_id,
                "display_name": f"Local tenant {tenant_id}",
                "enabled": True,
                "tenant_secrets": [local.secret],
                "database": {
                    "host": host,
                    "port": port,
                    "name": database_name,
                    "sslmode": "disable",
                },
            }
        )
    return SourceRegistry.model_validate(
        {"schema_version": 1, "local": True, "tenants": tenants}
    )


def dev_secret_files() -> dict[str, str]:
    """The name and contents of each secret file, from the environment."""
    tenants = local_tenant_ids()
    return {
        "db-admin.yaml": _credentials(tenants, "DBA_USER", "DBA_USER_PW"),
        "db-su.yaml": _credentials(tenants, "SU_USER", "SU_USER_PW"),
        # The API's temporary login until #709: the DBA login, because the QGIS
        # roles cannot write the jobs schema.
        "api-db.yaml": _credentials(tenants[:1], "DBA_USER", "DBA_USER_PW"),
        # The rendered local registry, as the API container reaches the databases.
        REGISTRY_FILE: dump_registry(render(local_registry(container_addresses()))),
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
