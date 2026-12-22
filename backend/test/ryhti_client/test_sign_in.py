"""Tests for the sign-in of the API (ADR 0004), run inside the test process.

The calls go through the endpoint with real headers, against the two local tenants. The
handler is replaced by one that records the SignedIn it gets, so these tests stop where
the sign-in ends; test_app.py follows a signed-in call into the tenant's database.
"""

from __future__ import annotations

import base64
import logging
from typing import TYPE_CHECKING
from unittest.mock import Mock

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql

from database.db_helper import UserCredentials
from services.ryhti_client.sign_in import DevelopmentFallback, decode_basic
from services.secrets_helper import read_su_credentials
from services.tenants_helper import RegistryError, dump_registry, render
from test.conftest import tenant_db_params
from test.ryhti_client.conftest import import_app

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path
    from types import ModuleType

    from httpx import Response

    from services.tenants_helper import SourceRegistry

    Headers = Callable[[str], dict[str, str]]
    Login = tuple[str, str]

FAILED = {
    "title": "Sign-in failed.",
    "details": {
        "error": "Check the tenant, the tenant secret and your database login."
    },
    "ryhti_response": None,
}

# A role that has a password but may not log in.
NOLOGIN_USER = UserCredentials(
    user="arho_test_nologin", password="arho_test_nologin_pw"
)

# No database listens on port 1.
CLOSED_PORT = 1


@pytest.fixture(scope="session")
def nologin_user(
    tenant_registry: SourceRegistry, qgis_user: UserCredentials
) -> UserCredentials:
    """NOLOGIN_USER, in the first tenant's cluster."""
    tenant = tenant_registry.tenants[0]
    su = read_su_credentials(tenant.tenant_id)
    with psycopg.connect(**tenant_db_params(tenant, su), autocommit=True) as connection:
        exists = connection.execute(
            "SELECT 1 FROM pg_roles WHERE rolname = %s", (NOLOGIN_USER.user,)
        ).fetchone()
        if not exists:
            connection.execute(
                sql.SQL("CREATE ROLE {} NOLOGIN PASSWORD {}").format(
                    sql.Identifier(NOLOGIN_USER.user),
                    sql.Literal(NOLOGIN_USER.password),
                )
            )
    return NOLOGIN_USER


@pytest.fixture
def handler(app: ModuleType, monkeypatch: pytest.MonkeyPatch) -> Mock:
    """Replaces the action handler: the tests stop where the sign-in ends.

    FastAPI calls it as handle_request(body, signed_in).
    """
    mock = Mock(return_value={"statusCode": 200, "body": {"title": "Done."}})
    monkeypatch.setattr(app, "handle_request", mock)
    return mock


def post(
    app: ModuleType, headers: dict[str, str], auth: Login | None = None
) -> Response:
    """Call the endpoint. auth is the login, which the client sends as HTTP Basic."""
    return TestClient(app.app).post(
        "/v0/ryhti", content=b"{}", headers=headers, auth=auth
    )


def login(user: UserCredentials) -> Login:
    return (user.user, user.password)


def use_registry(
    app: ModuleType,
    registry: SourceRegistry,
    fallback: DevelopmentFallback | None = None,
) -> None:
    """Sign the calls in against another registry than the one the module read."""
    app.app.state.tenant_registry = render(registry)
    app.app.state.development_fallback = fallback


# Signing in


@pytest.mark.parametrize("index", [0, 1])
def test_a_user_signs_in_to_each_tenant(
    app: ModuleType,
    handler: Mock,
    tenant_headers: Headers,
    tenant_registry: SourceRegistry,
    qgis_user: UserCredentials,
    index: int,
) -> None:
    tenant = tenant_registry.tenants[index]

    response = post(app, tenant_headers(tenant.tenant_id), login(qgis_user))

    assert response.status_code == 200
    handler.assert_called_once()
    signed_in = handler.call_args.args[1]
    assert signed_in.tenant_id == tenant.tenant_id
    assert signed_in.database == tenant.database
    assert signed_in.xroad == tenant.xroad
    assert signed_in.login == qgis_user
    assert signed_in.roles == frozenset({"arho_read_write"})


def test_a_password_may_contain_a_colon() -> None:
    encoded = base64.b64encode(b"planner:pass:word").decode()

    assert decode_basic(f"Basic {encoded}") == UserCredentials(
        user="planner",
        password="pass:word",  # noqa: S106
    )


def test_a_password_may_contain_letters_beyond_ascii() -> None:
    """FastAPI's HTTPBasic would refuse it: it decodes the login as ASCII."""
    encoded = base64.b64encode("planner:pääsy".encode()).decode()

    assert decode_basic(f"Basic {encoded}") == UserCredentials(
        user="planner",
        password="pääsy",  # noqa: S106
    )


# Failing


def mangle(
    case: str, headers: dict[str, str], qgis_user: UserCredentials
) -> Login | None:
    """Spoil one part of a correct sign-in. Returns the login to send, if any.

    The malformed cases write the Authorization header themselves, because no client
    sends it that way.
    """
    auth: Login | None = login(qgis_user)
    if case == "unknown tenant":
        headers["X-Arho-Tenant"] = "no-such-tenant"
    elif case == "wrong tenant secret":
        headers["X-Arho-Tenant-Secret"] = "x" * 44
    elif case == "tenant secret of the other tenant":
        headers["X-Arho-Tenant"] = "other"
    elif case == "wrong password":
        auth = (qgis_user.user, "wrong-password")
    elif case == "unknown user":
        auth = ("arho_no_such_user", qgis_user.password)
    elif case == "no tenant header":
        del headers["X-Arho-Tenant"]
    elif case == "no tenant secret":
        del headers["X-Arho-Tenant-Secret"]
    elif case == "no login":
        auth = None
    elif case == "not basic":
        auth = None
        headers["Authorization"] = "Bearer token"
    elif case == "not base64":
        auth = None
        headers["Authorization"] = "Basic %%%"
    elif case == "no colon":
        auth = None
        headers["Authorization"] = "Basic " + base64.b64encode(b"planner").decode()
    elif case == "empty password":
        auth = (qgis_user.user, "")
    elif case == "no headers":
        auth = None
        headers.clear()
    return auth


@pytest.mark.parametrize(
    "case",
    [
        "unknown tenant",
        "wrong tenant secret",
        "tenant secret of the other tenant",
        "wrong password",
        "unknown user",
        "no tenant header",
        "no tenant secret",
        "no login",
        "not basic",
        "not base64",
        "no colon",
        "empty password",
        "no headers",
    ],
)
def test_every_failed_sign_in_gets_the_same_401(
    app: ModuleType,
    handler: Mock,
    tenant_headers: Headers,
    qgis_user: UserCredentials,
    case: str,
) -> None:
    headers = tenant_headers("dev")
    auth = mangle(case, headers, qgis_user)

    response = post(app, headers, auth)

    assert response.status_code == 401
    assert response.json() == FAILED
    assert response.headers["WWW-Authenticate"] == "ArhoSignIn"
    handler.assert_not_called()


def test_a_role_that_may_not_log_in_gets_the_401(
    app: ModuleType,
    handler: Mock,
    tenant_headers: Headers,
    nologin_user: UserCredentials,
) -> None:
    response = post(app, tenant_headers("dev"), login(nologin_user))

    assert response.status_code == 401
    assert response.json() == FAILED
    handler.assert_not_called()


def test_a_disabled_tenant_gets_the_401(
    app: ModuleType,
    handler: Mock,
    tenant_headers: Headers,
    tenant_registry: SourceRegistry,
    qgis_user: UserCredentials,
) -> None:
    disabled = tenant_registry.tenants[0].model_copy(update={"enabled": False})
    use_registry(
        app,
        tenant_registry.model_copy(
            update={"tenants": [disabled, *tenant_registry.tenants[1:]]}
        ),
    )

    response = post(app, tenant_headers(disabled.tenant_id), login(qgis_user))

    assert response.status_code == 401
    assert response.json() == FAILED
    handler.assert_not_called()


def test_a_cluster_that_cannot_be_reached_gets_503(
    app: ModuleType,
    handler: Mock,
    tenant_headers: Headers,
    tenant_registry: SourceRegistry,
    qgis_user: UserCredentials,
    caplog: pytest.LogCaptureFixture,
) -> None:
    first = tenant_registry.tenants[0]
    closed = first.model_copy(
        update={"database": first.database.model_copy(update={"port": CLOSED_PORT})}
    )
    use_registry(
        app,
        tenant_registry.model_copy(
            update={"tenants": [closed, *tenant_registry.tenants[1:]]}
        ),
    )

    with caplog.at_level(logging.WARNING):
        response = post(app, tenant_headers(first.tenant_id), login(qgis_user))

    assert response.status_code == 503
    assert response.json() == {
        "title": "The database is not available.",
        "details": {
            "error": "The database could not be reached. Please try again later."
        },
        "ryhti_response": None,
    }
    assert "WWW-Authenticate" not in response.headers
    handler.assert_not_called()
    (record,) = [r for r in caplog.records if r.name.endswith("sign_in")]
    assert record.levelno == logging.ERROR
    assert repr(first.tenant_id) in record.getMessage()
    assert qgis_user.user not in record.getMessage()


# Logging


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("unknown tenant", "unknown tenant"),
        ("wrong tenant secret", "wrong tenant secret"),
        ("wrong password", "failed database login"),
        ("no login", "partial sign-in"),
        ("not basic", "malformed sign-in"),
    ],
)
def test_a_failed_sign_in_is_logged_without_the_secret_or_the_login(
    app: ModuleType,
    tenant_headers: Headers,
    qgis_user: UserCredentials,
    caplog: pytest.LogCaptureFixture,
    case: str,
    reason: str,
) -> None:
    headers = tenant_headers("dev")
    secret = headers["X-Arho-Tenant-Secret"]
    auth = mangle(case, headers, qgis_user)

    with caplog.at_level(logging.DEBUG):
        post(app, headers, auth)

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    (line,) = [r.getMessage() for r in warnings if "Sign-in failed" in r.getMessage()]
    assert reason in line
    assert repr(headers.get("X-Arho-Tenant")) in line
    assert "testclient" in line  # The source address that TestClient gives.
    for record in caplog.records:
        message = record.getMessage()
        assert secret not in message
        assert qgis_user.password not in message
        assert qgis_user.user not in message


# The development fallback


def test_without_the_fallback_a_call_without_headers_gets_401(
    app: ModuleType, handler: Mock
) -> None:
    assert app.development_fallback is None

    response = post(app, {})

    assert response.status_code == 401
    handler.assert_not_called()


def test_the_fallback_signs_in_a_call_without_headers(
    app: ModuleType,
    handler: Mock,
    tenant_registry: SourceRegistry,
    qgis_user: UserCredentials,
) -> None:
    first = tenant_registry.tenants[0]
    use_registry(app, tenant_registry, DevelopmentFallback(first.tenant_id, qgis_user))

    response = post(app, {})

    assert response.status_code == 200
    handler.assert_called_once()
    signed_in = handler.call_args.args[1]
    assert signed_in.tenant_id == first.tenant_id
    assert signed_in.login == qgis_user


def test_the_fallback_never_takes_a_partial_sign_in(
    app: ModuleType,
    handler: Mock,
    tenant_registry: SourceRegistry,
    qgis_user: UserCredentials,
) -> None:
    first = tenant_registry.tenants[0]
    use_registry(app, tenant_registry, DevelopmentFallback(first.tenant_id, qgis_user))

    response = post(app, {"X-Arho-Tenant": first.tenant_id})

    assert response.status_code == 401
    handler.assert_not_called()


def test_the_setting_turns_the_fallback_on_with_a_warning(
    monkeypatch: pytest.MonkeyPatch,
    app_secrets: Path,
    tenant_registry: SourceRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("ARHO_DEV_LOGIN_FALLBACK", "true")

    with caplog.at_level(logging.WARNING):
        module = import_app(monkeypatch, app_secrets)

    assert module.development_fallback is not None
    assert module.development_fallback.tenant_id == tenant_registry.tenants[0].tenant_id
    assert any(
        "ARHO_DEV_LOGIN_FALLBACK is on" in r.getMessage() for r in caplog.records
    )


# Starting


def test_the_api_does_not_start_with_a_plain_registry(
    monkeypatch: pytest.MonkeyPatch, app_secrets: Path, tenant_registry: SourceRegistry
) -> None:
    (app_secrets / "tenants.yaml").write_text(
        dump_registry(tenant_registry), encoding="utf-8"
    )

    with pytest.raises(RegistryError, match="is a plain secret"):
        import_app(monkeypatch, app_secrets)
