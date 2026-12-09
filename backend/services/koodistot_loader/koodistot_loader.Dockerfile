# Management image (ADR 0009). Build from backend/:
#   docker build -f services/koodistot_loader/koodistot_loader.Dockerfile .
FROM python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

ENV PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

# Install Python dependencies
COPY services/koodistot_loader/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt && rm /tmp/requirements.txt

# Copy database python package
COPY database database

# Copy service code
COPY services/koodistot_loader koodistot_loader

USER 10001:10001
ENTRYPOINT ["python", "-m", "koodistot_loader"]
