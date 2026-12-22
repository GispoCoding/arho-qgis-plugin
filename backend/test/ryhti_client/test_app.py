"""Tests for the web layer of the API (ADR 0010), run inside the test process.

The actions are tested through the API in test/test_services.py.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import sqlalchemy
from fastapi.testclient import TestClient

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import ModuleType

    import pytest

    from database import models
    from database.db_helper import UserCredentials
    from services.tenants_helper import SignedIn, SourceRegistry

    SignedInAs = Callable[[str, UserCredentials], SignedIn]

# A body longer than the 1000 bytes from which the API compresses.
LONG_BODY = {"title": "Long.", "details": {"error": "x" * 2000}, "ryhti_response": None}


def test_health_answers_without_the_database(app: ModuleType) -> None:
    response = TestClient(app.app).get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_status_and_body_of_the_action(
    signed_in_app: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The action's statusCode is the HTTP status, and its body the JSON body."""
    app = signed_in_app
    monkeypatch.setattr(
        app,
        "handle_request",
        lambda _body, _signed_in: {"statusCode": 409, "body": LONG_BODY},
    )

    response = TestClient(app.app).post(
        "/v0/ryhti", content=b"{}", headers={"Accept-Encoding": "identity"}
    )

    assert response.status_code == 409
    assert "content-encoding" not in response.headers
    assert response.json() == LONG_BODY


def test_long_answer_is_gzipped_when_the_caller_accepts_it(
    signed_in_app: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = signed_in_app
    monkeypatch.setattr(
        app,
        "handle_request",
        lambda _body, _signed_in: {"statusCode": 200, "body": LONG_BODY},
    )

    response = TestClient(app.app).post(
        "/v0/ryhti", content=b"{}", headers={"Accept-Encoding": "gzip"}
    )

    assert response.headers["content-encoding"] == "gzip"
    # httpx decompresses it.
    assert response.json() == LONG_BODY


def test_bad_json_gets_the_500_of_unhandled_errors(signed_in_app: ModuleType) -> None:
    response = TestClient(signed_in_app.app).post("/v0/ryhti", content=b"{not json")

    assert response.status_code == 500
    assert response.json()["title"] == "Internal Server Error."


def test_no_api_description_pages(app: ModuleType) -> None:
    client = TestClient(app.app)

    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404, path


class FakeS3:
    """Takes the exported plan and gives a fake download URL, in the test process."""

    def put_object(self, **_kwargs: Any) -> None:  # noqa: ANN401
        pass

    def generate_presigned_url(self, *_args: Any, **_kwargs: Any) -> str:  # noqa: ANN401
        return "https://s3.example/export.json"


def test_a_call_reaches_only_the_database_of_its_tenant(
    app: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    signed_in_as: SignedInAs,
    tenant_registry: SourceRegistry,
    qgis_user: UserCredentials,
    complete_test_plan: models.Plan,
) -> None:
    """The plan is in the first tenant's database only: the same call as the same user
    finds it there and not in the other tenant's.
    """
    monkeypatch.setattr(app, "s3_client", FakeS3())
    request = {"action": "get_plan", "plan_uuid": complete_test_plan.id}
    first, other = (t.tenant_id for t in tenant_registry.tenants)

    found = app.handle_request(
        json.dumps(request).encode(), signed_in_as(first, qgis_user)
    )
    not_found = app.handle_request(
        json.dumps(request).encode(), signed_in_as(other, qgis_user)
    )

    assert found["statusCode"] == 200
    assert not_found["statusCode"] == 404


def test_the_api_connects_as_the_user(
    app: ModuleType, signed_in: SignedIn, complete_test_plan: models.Plan
) -> None:
    """The triggers name the session user as the modifier, so the user's edits through
    the API are theirs, not the API's.
    """
    engine = sqlalchemy.create_engine(app.database_url(signed_in))
    with engine.begin() as connection:
        connection.execute(
            sqlalchemy.text("UPDATE hame.plan SET validated_at = now() WHERE id = :id"),
            {"id": complete_test_plan.id},
        )
        modifier = connection.execute(
            sqlalchemy.text(
                "SELECT session_user, modifier FROM hame.plan WHERE id = :id"
            ),
            {"id": complete_test_plan.id},
        ).one()
    engine.dispose()

    assert tuple(modifier) == (signed_in.login.user, signed_in.login.user)
