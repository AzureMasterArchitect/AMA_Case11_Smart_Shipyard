# Control-tower UI (component C01): FastAPI backend-for-frontend + static single-page app.
# Build context: repository root (azure.yaml: docker.context ../..).

# Stage 1: vendor MSAL.js (@azure/msal-browser, pinned version, SHA-512 verified; 06 section 4.4).
FROM python:3.12-slim AS msal
COPY src/ui/vendor_msal.py /build/vendor_msal.py
RUN python /build/vendor_msal.py --dest /build/vendor

# Stage 2: runtime
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SHIPYARD_DATA_DIR=/app/data \
    PYTHONPATH=/app/src/shared:/app/src/ui

WORKDIR /app

COPY src/ui/requirements.txt /app/src/ui/requirements.txt
RUN pip install --no-cache-dir -r /app/src/ui/requirements.txt

COPY src/shared/shipyard_common /app/src/shared/shipyard_common
COPY src/ui/shipyard_ui /app/src/ui/shipyard_ui
COPY src/ui/static /app/src/ui/static
COPY --from=msal /build/vendor /app/src/ui/static/vendor

RUN rm -f /app/src/ui/static/vendor/.gitignore \
    && useradd --create-home --uid 10001 shipyard
USER 10001

EXPOSE 8000
CMD ["python", "-m", "uvicorn", "shipyard_ui.app:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
