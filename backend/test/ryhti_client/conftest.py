from __future__ import annotations

import base64
import importlib.util
import shutil
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from services.secrets_helper import secrets_dir
from services.tenants_helper import REGISTRY_FILE

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import ModuleType

    from database.db_helper import UserCredentials
    from services.tenants_helper import SourceRegistry

# The job time limit (ADR 0006).
JOB_TIME_LIMIT_SECONDS = "900"

APP = Path(__file__).parents[2] / "services" / "ryhti_client" / "app.py"


@pytest.fixture
def app(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, rendered_registry_dir: Path
) -> ModuleType:
    """The API module with the job settings of the server.

    The module reads its settings and secrets when it is imported, so each test
    imports it anew. The login is the test database's; the SYKE key is a dummy. The
    registry is the rendered local one, with the two tenants' host addresses.
    """
    shutil.copy(secrets_dir() / "api-db.yaml", tmp_path / "api-db.yaml")
    shutil.copy(rendered_registry_dir / REGISTRY_FILE, tmp_path / REGISTRY_FILE)
    (tmp_path / "syke-apikey").write_text("test-apikey\n", encoding="utf-8")
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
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
def sign_in_headers(
    tenant_registry: SourceRegistry,
) -> Callable[[str, UserCredentials], dict[str, str]]:
    """Make the three sign-in headers of a call for a tenant and a user (ADR 0004)."""

    def headers(tenant_id: str, login: UserCredentials) -> dict[str, str]:
        tenant = tenant_registry.tenant(tenant_id)
        assert tenant is not None
        basic = base64.b64encode(f"{login.user}:{login.password}".encode()).decode()
        return {
            "X-Arho-Tenant": tenant_id,
            "X-Arho-Tenant-Secret": tenant.tenant_secrets[0],
            "Authorization": f"Basic {basic}",
        }

    return headers
