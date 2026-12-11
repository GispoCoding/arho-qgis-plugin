# Management image (ADR 0009). Build from backend/:
#   docker build -f services/db_manager/db_manager.Dockerfile .
FROM python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

ENV PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

# Install Python dependencies
COPY services/db_manager/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt && rm /tmp/requirements.txt

# Copy database python package
COPY database database

# Alembic configuration and migrations
COPY alembic.ini ./
COPY migrations migrations

# Copy service code
COPY services/db_manager db_manager

USER 10001:10001
ENTRYPOINT ["python", "-m", "db_manager"]
