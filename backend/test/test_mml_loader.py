from __future__ import annotations

import os
from typing import TYPE_CHECKING
from unittest.mock import Mock

import pytest

from services.mml_loader import mml_loader
from services.mml_loader.mml_loader import MMLLoader

if TYPE_CHECKING:
    from collections.abc import Callable

    from requests_mock.request import _RequestObjectProxy
    from sqlalchemy.orm import Session

    from database import codes


@pytest.fixture
def mock_mml(requests_mock):
    def match_request_body(request: _RequestObjectProxy):
        return request.json() == {
            "id": "hallinnolliset_aluejaot_vektori_koko_suomi",
            "inputs": {
                "fileFormatInput": "GML",
                "dataSetInput": "kuntajako_10k",
                "yearInput": 2025,
            },
        }

    requests_mock.post(
        "https://avoin-paikkatieto.maanmittauslaitos.fi/tiedostopalvelu/ogcproc/v1/processes/hallinnolliset_aluejaot_vektori_koko_suomi/execution?api-key=mock_apikey",
        json={"jobID": "whatever"},
        request_headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
        additional_matcher=match_request_body,
        status_code=200,
    )
    path = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "test_mml_loader_geom.zip"
    )
    with open(path, "rb") as zip_file:
        requests_mock.get(
            "https://avoin-paikkatieto.maanmittauslaitos.fi/tiedostopalvelu/dl/v1/whatever/TietoaKuntajaosta_2025_10k.zip",
            body=zip_file,
            headers={"Content-Type": "application/zip"},
            status_code=200,
        )
        yield


@pytest.fixture
def loader(
    dba_connection_string: str,
    municipality_instance: codes.Municipality,
    administrative_region_instance: codes.AdministrativeRegion,
) -> MMLLoader:
    return MMLLoader(dba_connection_string, api_key="mock_apikey")


def test_get_geometries(mock_mml: Callable, loader: MMLLoader) -> None:
    geoms = loader.get_geometries()
    assert len(geoms) == 2


def test_save_geometries(
    session: Session,
    mock_mml: Callable,
    loader: MMLLoader,
    municipality_instance: codes.Municipality,
    administrative_region_instance: codes.AdministrativeRegion,
) -> None:
    geoms = loader.get_geometries()
    msg = loader.save_geometries(geoms)
    assert msg == "2 inserted or updated. 0 deleted."
    session.refresh(municipality_instance)
    session.refresh(administrative_region_instance)
    assert municipality_instance.geom
    assert administrative_region_instance.geom


@pytest.fixture
def load_geometries(monkeypatch: pytest.MonkeyPatch) -> Mock:
    mock = Mock()
    monkeypatch.setattr(mml_loader, "load_geometries", mock)
    return mock


def test_command_with_an_argument_exits_with_2(load_geometries: Mock) -> None:
    with pytest.raises(SystemExit) as exit_info:
        mml_loader.main(["--year", "2025"])

    assert exit_info.value.code == 2
    load_geometries.assert_not_called()
