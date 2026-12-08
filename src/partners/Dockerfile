# Mock partners (component C08): one A2A app with three personas. Build context: repository root.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SHIPYARD_DATA_DIR=/app/data \
    PYTHONPATH=/app/src/shared:/app/src/partners

WORKDIR /app

COPY src/partners/requirements.txt /app/src/partners/requirements.txt
RUN pip install --no-cache-dir -r /app/src/partners/requirements.txt

# The personas and the allowlist live in shipyard_common (incl. data/wp_allowlist.json); no data folder needed.
COPY src/shared/shipyard_common /app/src/shared/shipyard_common
COPY src/partners/shipyard_partners /app/src/partners/shipyard_partners

RUN useradd --create-home --uid 10001 shipyard
USER 10001

EXPOSE 8082
CMD ["python", "-m", "uvicorn", "shipyard_partners.app:app", "--host", "0.0.0.0", "--port", "8082", "--proxy-headers", "--forwarded-allow-ips", "*"]
