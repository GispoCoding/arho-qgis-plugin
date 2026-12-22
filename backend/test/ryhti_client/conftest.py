from __future__ import annotations

import importlib.util
import shutil
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from services.secrets_helper import read_dba_credentials
from services.tenants_helper import REGISTRY_FILE, SignedIn

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import ModuleType

    from database.db_helper import UserCredentials
    from services.tenants_helper import SourceRegistry

    SignedInAs = Callable[[str, UserCredentials], SignedIn]

# The job time limit (ADR 0006).
JOB_TIME_LIMIT_SECONDS = "900"

APP = Path(__file__).parents[2] / "services" / "ryhti_client" / "app.py"


def import_app(monkeypatch: pytest.MonkeyPatch, secrets: Path) -> ModuleType:
    """Import the API module anew, with its secret files in the directory secrets.

    The module reads its settings and secrets when it is imported, so each test
    imports it anew, with the job settings of the server.
    """
    monkeypatch.setenv("SECRETS_DIR", str(secrets))
    monkeypatch.setenv("JOB_TIME_LIMIT_SECONDS", JOB_TIME_LIMIT_SECONDS)
    monkeypatch.setenv("RYHTI_FILES_BUCKET", "ryhti-files")
    monkeypatch.setenv("AWS_REGION_NAME", "eu-north-1")
    monkeypatch.delenv("DEBUGPY", raising=False)
    spec = importlib.util.spec_from_file_location("services.ryhti_client.app", APP)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "services.ryhti_client.app", module)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def app_secrets(
    tmp_path: Path, rendered_registry_dir: Path, secrets_directory: Path
) -> Path:
    """The API's secret files: the test database's temporary login, a dummy SYKE key
    and the rendered local registry, with the two tenants' host addresses.
    """
    shutil.copy(secrets_directory / "api-db.yaml", tmp_path / "api-db.yaml")
    shutil.copy(rendered_registry_dir / REGISTRY_FILE, tmp_path / REGISTRY_FILE)
    (tmp_path / "syke-apikey").write_text("test-apikey\n", encoding="utf-8")
    return tmp_path


@pytest.fixture
def app(monkeypatch: pytest.MonkeyPatch, app_secrets: Path) -> ModuleType:
    """The API module, with the development fallback off."""
    monkeypatch.delenv("ARHO_DEV_LOGIN_FALLBACK", raising=False)
    return import_app(monkeypatch, app_secrets)


@pytest.fixture
def signed_in_as(tenant_registry: SourceRegistry) -> SignedInAs:
    """Make the SignedIn that the sign-in gives a user of a tenant, without the call.

    For the tests of what comes after the sign-in. The roles are the QGIS test user's.
    """

    def make(tenant_id: str, login: UserCredentials) -> SignedIn:
        tenant = tenant_registry.tenant(tenant_id)
        assert tenant is not None
        return SignedIn(
            tenant_id=tenant.tenant_id,
            database=tenant.database,
            xroad=tenant.xroad,
            login=login,
            roles=frozenset({"arho_read_write"}),
        )

    return make


@pytest.fixture
def signed_in(
    signed_in_as: SignedInAs,
    tenant_registry: SourceRegistry,
    qgis_user: UserCredentials,
) -> SignedIn:
    """The QGIS test user, signed in to the first tenant."""
    return signed_in_as(tenant_registry.tenants[0].tenant_id, qgis_user)


@pytest.fixture(scope="session")
def first_tenant_dba(
    tenant_registry: SourceRegistry, secrets_directory: Path
) -> UserCredentials:
    """The first tenant's DBA login, from the test's secret files.

    Not from SECRETS_DIR: the app fixture points it at the API's own secret files,
    which leave out db-admin.yaml as the API container does.
    """
    return read_dba_credentials(tenant_registry.tenants[0].tenant_id, secrets_directory)


@pytest.fixture
def dba_signed_in(
    signed_in_as: SignedInAs,
    tenant_registry: SourceRegistry,
    first_tenant_dba: UserCredentials,
) -> SignedIn:
    """DBA, signed in to the first tenant: the jobs need it until #756 grants them."""
    return signed_in_as(tenant_registry.tenants[0].tenant_id, first_tenant_dba)


@pytest.fixture
def signed_in_app(app: ModuleType, signed_in: SignedIn) -> ModuleType:
    """The API module, with every call signed in as the QGIS test user."""
    app.app.dependency_overrides[app.sign_in] = lambda: signed_in
    return app
