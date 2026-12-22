"""The local registry with its two tenants, which the API tests rely on (#709)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import psycopg

from dev_secrets import container_addresses, write_dev_secrets
from services.secrets_helper import read_dba_credentials
from services.tenants_helper import check_credential_files, read_tenant_registry
from test.conftest import tenant_db_params, tenant_root_db_params

if TYPE_CHECKING:
    from pathlib import Path

    from database.db_helper import UserCredentials
    from services.tenants_helper import SourceRegistry


def test_dev_secrets_writes_a_rendered_registry_that_matches_the_logins(
    tmp_path: Path,
) -> None:
    write_dev_secrets(tmp_path)

    registry = read_tenant_registry(tmp_path)

    assert registry.local
    addresses = {
        t.tenant_id: (t.database.host, t.database.port) for t in registry.tenants
    }
    assert addresses == container_addresses()
    db_admin, db_su = tmp_path / "db-admin.yaml", tmp_path / "db-su.yaml"
    assert check_credential_files(registry, db_admin, db_su) == []


def test_each_local_tenant_has_its_own_migrated_cluster(
    tenant_registry: SourceRegistry, hame_database_migrated: None
) -> None:
    clusters = set()
    for tenant in tenant_registry.tenants:
        with psycopg.connect(**tenant_root_db_params(tenant)) as connection:
            row = connection.execute(
                "SELECT system_identifier FROM pg_control_system()"
            ).fetchone()
        assert row is not None
        clusters.add(row[0])
        dba = read_dba_credentials(tenant.tenant_id)
        with psycopg.connect(**tenant_db_params(tenant, dba)) as connection:
            assert connection.execute(
                "SELECT version_num FROM alembic_version"
            ).fetchone()

    assert len(clusters) == len(tenant_registry.tenants) == 2


def test_the_qgis_test_user_reads_and_writes_but_is_not_dba(
    tenant_registry: SourceRegistry, qgis_user: UserCredentials
) -> None:
    for tenant in tenant_registry.tenants:
        with psycopg.connect(**tenant_db_params(tenant, qgis_user)) as connection:
            row = connection.execute(
                "SELECT pg_has_role(current_user, 'arho_read_write', 'MEMBER'),"
                " rolsuper, current_user"
                " FROM pg_roles WHERE rolname = current_user"
            ).fetchone()
        assert row == (True, False, qgis_user.user)
        assert qgis_user.user != read_dba_credentials(tenant.tenant_id).user
