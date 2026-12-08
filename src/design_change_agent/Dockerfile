# Design-Change Impact Agent (component C07), enclave environment. Build context: repository root.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SHIPYARD_DATA_DIR=/app/data \
    PYTHONPATH=/app/src/shared:/app/src/design_change_agent

WORKDIR /app

COPY src/design_change_agent/requirements.txt /app/src/design_change_agent/requirements.txt
RUN pip install --no-cache-dir -r /app/src/design_change_agent/requirements.txt

# No data folder: in Azure the enclave data is read from enclave Blob Storage (DATA_BACKEND=azure), so no
# client-confidential file is baked into the image.
COPY src/shared/shipyard_common /app/src/shared/shipyard_common
COPY src/design_change_agent/shipyard_design_agent /app/src/design_change_agent/shipyard_design_agent

RUN useradd --create-home --uid 10001 shipyard
USER 10001

EXPOSE 8081
CMD ["python", "-m", "uvicorn", "shipyard_design_agent.app:app", "--host", "0.0.0.0", "--port", "8081", "--proxy-headers", "--forwarded-allow-ips", "*"]
