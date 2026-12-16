from __future__ import annotations

import importlib.util
import shutil
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from services.secrets_helper import secrets_dir

if TYPE_CHECKING:
    from types import ModuleType

# The job time limit (ADR 0006).
JOB_TIME_LIMIT_SECONDS = "900"

APP = Path(__file__).parents[2] / "services" / "ryhti_client" / "app.py"


@pytest.fixture
def app(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> ModuleType:
    """The API module with the job settings of the server.

    The module reads its settings and secrets when it is imported, so each test
    imports it anew. The login is the test database's; the SYKE key is a dummy.
    """
    shutil.copy(secrets_dir() / "api-db.yaml", tmp_path / "api-db.yaml")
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
