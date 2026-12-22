"""Run the API service: python -m services.ryhti_client (ADR 0010)."""

import logging
import os

import uvicorn

logging.basicConfig(level=logging.INFO)
# Our code only: DEBUG here logs the request payloads, not the libraries' debug lines.
logging.getLogger("services.ryhti_client").setLevel(
    os.environ.get("RYHTI_CLIENT_LOG_LEVEL", "INFO")
)

# Imported after the logging set-up, so that the lines logged at import are kept.
from services.ryhti_client.app import app  # noqa: E402

# One process (ADR 0006). uvicorn reads the trusted proxy from FORWARDED_ALLOW_IPS.
uvicorn.run(app, host="0.0.0.0", port=8000)  # noqa: S104
