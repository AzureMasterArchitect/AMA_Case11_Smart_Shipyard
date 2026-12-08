# Orchestrator (component C02): Agent Framework workflow and the four tower agents. Build context: repository root.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SHIPYARD_DATA_DIR=/app/data \
    PYTHONPATH=/app/src/shared:/app/src/orchestrator

WORKDIR /app

COPY src/orchestrator/requirements.txt /app/src/orchestrator/requirements.txt
RUN pip install --no-cache-dir -r /app/src/orchestrator/requirements.txt

# No data folder: in Azure yard data comes from the MCP yard tools, knowledge from AI Search and run state
# (records, events, proposals, checkpoints) from Cosmos DB (DATA_BACKEND=azure).
COPY src/shared/shipyard_common /app/src/shared/shipyard_common
COPY src/orchestrator/shipyard_orchestrator /app/src/orchestrator/shipyard_orchestrator

RUN useradd --create-home --uid 10001 shipyard
USER 10001

EXPOSE 8088
CMD ["python", "-m", "uvicorn", "shipyard_orchestrator.app:app", "--host", "0.0.0.0", "--port", "8088", "--proxy-headers", "--forwarded-allow-ips", "*"]
