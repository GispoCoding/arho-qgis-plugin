from __future__ import annotations

import pytest

from database.db_helper import get_secret


def test_get_secret_reads_the_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_APIKEY", "local-key")

    assert get_secret("TEST_APIKEY") == "local-key"


def test_get_secret_raises_without_the_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TEST_APIKEY", raising=False)

    with pytest.raises(ValueError, match="TEST_APIKEY is not set"):
        get_secret("TEST_APIKEY")
