from __future__ import annotations

import argparse
import io
import logging
import os
import tempfile
import time
import zipfile
from typing import TYPE_CHECKING, Any, ClassVar, cast
from xml.etree import ElementTree

import pygml
import requests
from geoalchemy2.shape import from_shape
from shapely.geometry import MultiPolygon, shape
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

# SQLAlchemy needs all the models to be imported to make relationships mapper to work
from database import codes, models  # noqa: F401 # pyright: ignore[reportUnusedImport]
from database.codes import AdministrativeRegion, Municipality
from database.db_helper import (
    DbUser,
    get_connection_parameters,
    get_connection_string,
    get_secret,
    get_user_credentials,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from shapely import Polygon

"""
For populating administrative regions (Maakunta) and municipalities (Kunta) with
geometries, adapted from Tarmo lambda functions
"""

LOGGER = logging.getLogger()

user_credentials = get_user_credentials(
    DbUser.DBA
)  # Get DB credentials once at cold start.


def gml_polygons_to_multipolygon(gml_polygons: list[str]) -> MultiPolygon:
    shapes: list[Polygon] = []
    for gml_string in gml_polygons:
        gml_object = pygml.parse(gml_string)
        shapely_shape = shape(gml_object.__geo_interface__)
        if shapely_shape.geom_type != "Polygon":
            LOGGER.warning(
                "Expected Polygon geometry but got %s", shapely_shape.geom_type
            )
            continue
        shapes.append(cast("Polygon", shapely_shape))

    return MultiPolygon(shapes)


class MMLLoader:
    HEADERS: ClassVar[dict[str, str]] = {
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    api_base = "https://avoin-paikkatieto.maanmittauslaitos.fi/tiedostopalvelu/ogcproc/v1/processes/hallinnolliset_aluejaot_vektori_koko_suomi"
    job_api_base = (
        "https://avoin-paikkatieto.maanmittauslaitos.fi/tiedostopalvelu/dl/v1/"
    )
    payload: ClassVar[dict[str, Any]] = {
        "id": "hallinnolliset_aluejaot_vektori_koko_suomi",
        "inputs": {
            "fileFormatInput": "GML",
            "dataSetInput": "kuntajako_10k",
            "yearInput": 2025,
        },
    }

    def __init__(
        self, connection_string: str, api_url: str | None = None, api_key: str = ""
    ) -> None:
        if api_url:
            self.api_base = api_url
        self.api_key = api_key

        engine = create_engine(connection_string)
        self.Session = sessionmaker(bind=engine)
        LOGGER.info("Loader initialized")

    def get_geometries(self) -> dict[str, MultiPolygon]:
        """Gets administrative region geometries from from MML OGC API Process."""
        session = requests.Session()

        with tempfile.TemporaryDirectory() as output_dir:
            year = str(self.payload["inputs"]["yearInput"])
            size = str(self.payload["inputs"]["dataSetInput"]).split("_")[-1]

            url = f"{self.api_base}/execution?api-key={self.api_key}"
            LOGGER.info("Starting OGC API process on %s/execution", self.api_base)
            r = session.post(url, headers=self.HEADERS, json=self.payload)
            r.raise_for_status()
            id_job = r.json()["jobID"]
            url_results = (
                f"{self.job_api_base}{id_job}/TietoaKuntajaosta_{year}_{size}.zip"
            )

            max_retries = 100
            attempts = 0
            while attempts < max_retries:
                try:
                    r = session.get(url_results)
                    r.raise_for_status()
                    break
                except requests.exceptions.HTTPError:
                    time.sleep(3)
                attempts += 1
                if attempts == max_retries:
                    raise requests.exceptions.RetryError(
                        f"Maximum retry limit of {max_retries} reached."
                    )

            zip_data = io.BytesIO(r.content)

            with zipfile.ZipFile(zip_data, "r") as zip_ref:
                zip_ref.extractall(output_dir)

            geoms = self.parse_gml(output_dir, year, size)

        return geoms

    def parse_gml(
        self, output_dir: str, year: str, size: str
    ) -> dict[str, MultiPolygon]:
        """Parses a GML file to extract geometry data"""
        tree = ElementTree.parse(
            f"{output_dir}/SuomenHallinnollisetYksikot_{year}_{size}.xml"
        )
        root = tree.getroot()
        namespaces = {
            "gml": "http://www.opengis.net/gml/3.2",
            f"au{size}": f"http://xml.nls.fi/inspire/au/4.0/{size}",
        }

        with self.Session() as session:
            region_codes = [
                value[0]
                for value in (
                    session.query(AdministrativeRegion.value)
                    .order_by(AdministrativeRegion.value)
                    .all()
                )
            ]
            municipality_codes = [
                value[0]
                for value in (
                    session.query(Municipality.value).order_by(Municipality.value).all()
                )
            ]

        polygons: dict[str, list] = {}

        au_elements = root.findall(f".//au{size}:AdministrativeUnit_{size}", namespaces)
        prefix = "{" + namespaces["gml"] + "}"
        for au_elem in au_elements:
            au_id = au_elem.get(prefix + "id")

            if au_id and (
                au_id.startswith(
                    (
                        "FI_AU_ADMINISTRATIVEUNIT_REGION_",
                        "FI_AU_ADMINISTRATIVEUNIT_MUNICIPALITY_",
                    )
                )
            ):
                gml_elements = au_elem.findall(".//gml:*", namespaces)
                for gml_elem in gml_elements:
                    gml_string = ElementTree.tostring(
                        gml_elem, encoding="unicode", method="xml"
                    )
                    # Extract polygons
                    if gml_string.startswith("<ns0:Polygon"):
                        id = au_id.split("_")[-1]
                        if id in polygons:
                            polygons[id].append(gml_string)
                        else:
                            polygons[id] = [gml_string]

        # Parse GML elements into shapely geometries
        geoms: dict[str, MultiPolygon] = {}
        for region_code in region_codes:
            if region_code in polygons:
                geoms[region_code] = gml_polygons_to_multipolygon(polygons[region_code])

        for municipality_code in municipality_codes:
            if municipality_code in polygons:
                geoms[municipality_code] = gml_polygons_to_multipolygon(
                    polygons[municipality_code]
                )

        return geoms

    def save_geometries(self, geoms: dict[str, MultiPolygon]) -> str:
        """Save all geometries into the corresponding tables."""
        successful_actions = 0
        with self.Session() as session:
            admin_regions = session.query(AdministrativeRegion).all()
            municipalities = session.query(Municipality).all()
            for admin_region in admin_regions:
                LOGGER.info(
                    "Adding geometry to administrative region %s...", admin_region.value
                )
                if geom := geoms.get(admin_region.value):
                    admin_region.geom = from_shape(geom)
                    LOGGER.info(
                        "Geometry added to administrative region %s", admin_region.value
                    )
                    successful_actions += 1
            for municipality in municipalities:
                LOGGER.info("Adding geometry to municipality %s...", municipality.value)
                if geom := geoms.get(municipality.value):
                    municipality.geom = from_shape(geom)
                    LOGGER.info("Geometry added to municipality %s", municipality.value)
                    successful_actions += 1
            session.commit()
        msg = f"{successful_actions} inserted or updated. 0 deleted."
        LOGGER.info(msg)
        return msg


def load_geometries() -> None:
    """Load the geometries of the regions and municipalities into the main database."""
    api_key = get_secret("MML_APIKEY")

    connection_params = get_connection_parameters(
        user_credentials, os.environ["DB_MAIN_NAME"]
    )
    loader = MMLLoader(get_connection_string(**connection_params), api_key=api_key)
    LOGGER.info("Getting objects...")
    geoms = loader.get_geometries()

    LOGGER.info("Saving objects...")
    loader.save_geometries(geoms)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="mml_loader",
        description="Load the geometries of the regions and municipalities from MML "
        "into the main database.",
    )
    parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO)
    load_geometries()
