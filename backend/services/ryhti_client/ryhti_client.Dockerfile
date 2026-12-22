# API image (ADR 0010). Build from backend/:
#   docker build -f services/ryhti_client/ryhti_client.Dockerfile .
FROM python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

ENV PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

# Install Python dependencies. pip needs git for ryhti-api-client; git leaves the image
# in the same layer.
COPY services/ryhti_client/requirements.txt /tmp/requirements.txt
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && pip install --no-cache-dir -r /tmp/requirements.txt \
    && apt-get purge -y --auto-remove git \
    && rm -rf /var/lib/apt/lists/* /tmp/requirements.txt

# Copy database python package
COPY database database

# The services package keeps the repository's layout, so that the imports are the same
# in the image and on the host: the service, and the secrets helper (ADR 0009)
COPY services/__init__.py services/secrets_helper.py services/tenants_helper.py services/

# Copy service code
COPY services/ryhti_client services/ryhti_client

# Not the UID of the management images, which read other secrets (ADR 0009, "Isolation")
USER 10002:10002
EXPOSE 8000
# Exec form, so that uvicorn itself gets SIGTERM (ADR 0010)
CMD ["python", "-m", "services.ryhti_client"]
