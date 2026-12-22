"""Tests for the web layer of the API (ADR 0010), run inside the test process.

The actions are tested through the API in test/test_services.py.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi.testclient import TestClient

if TYPE_CHECKING:
    from types import ModuleType

    import pytest

# A body longer than the 1000 bytes from which the API compresses.
LONG_BODY = {"title": "Long.", "details": {"error": "x" * 2000}, "ryhti_response": None}


def test_health_answers_without_the_database(app: ModuleType) -> None:
    response = TestClient(app.app).get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_status_and_body_of_the_action(
    app: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The action's statusCode is the HTTP status, and its body the JSON body."""
    monkeypatch.setattr(
        app, "handle_request", lambda _body: {"statusCode": 409, "body": LONG_BODY}
    )

    response = TestClient(app.app).post(
        "/v0/ryhti", content=b"{}", headers={"Accept-Encoding": "identity"}
    )

    assert response.status_code == 409
    assert "content-encoding" not in response.headers
    assert response.json() == LONG_BODY


def test_long_answer_is_gzipped_when_the_caller_accepts_it(
    app: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        app, "handle_request", lambda _body: {"statusCode": 200, "body": LONG_BODY}
    )

    response = TestClient(app.app).post(
        "/v0/ryhti", content=b"{}", headers={"Accept-Encoding": "gzip"}
    )

    assert response.headers["content-encoding"] == "gzip"
    # httpx decompresses it.
    assert response.json() == LONG_BODY


def test_bad_json_gets_the_500_of_unhandled_errors(app: ModuleType) -> None:
    response = TestClient(app.app).post("/v0/ryhti", content=b"{not json")

    assert response.status_code == 500
    assert response.json()["title"] == "Internal Server Error."


def test_no_api_description_pages(app: ModuleType) -> None:
    client = TestClient(app.app)

    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404, path
