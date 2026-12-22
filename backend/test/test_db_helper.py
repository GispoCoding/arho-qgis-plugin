from __future__ import annotations

import pytest
from sqlalchemy.engine import make_url

from database.db_helper import get_connection_string, get_secret


def test_get_secret_reads_the_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_APIKEY", "local-key")

    assert get_secret("TEST_APIKEY") == "local-key"


def test_get_secret_raises_without_the_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TEST_APIKEY", raising=False)

    with pytest.raises(ValueError, match="TEST_APIKEY is not set"):
        get_secret("TEST_APIKEY")


def test_connection_string_escapes_the_password() -> None:
    """A password the user typed in QGIS may hold any character of a URL."""
    password = "p@ss:w/rd%#?"  # noqa: S105 (a test value)

    url = make_url(get_connection_string("db", "5432", "arho", "user", password))

    assert url.password == password
    assert url.username == "user"
    assert url.host == "db"
    assert url.port == 5432
    assert url.database == "arho"


def test_connection_string_carries_the_tls_settings() -> None:
    url = make_url(
        get_connection_string(
            "db",
            "5432",
            "arho",
            "user",
            "password",
            sslmode="require",
            channel_binding="require",
            require_auth="scram-sha-256",
        )
    )

    assert dict(url.query) == {
        "sslmode": "require",
        "channel_binding": "require",
        "require_auth": "scram-sha-256",
    }


def test_connection_string_leaves_out_the_settings_not_given() -> None:
    assert "?" not in get_connection_string("db", "5432", "arho", "user", "password")
