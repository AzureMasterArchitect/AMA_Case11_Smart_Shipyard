# Constraint solver (component C09). Build context: repository root (azure.yaml: docker.context ../..).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SHIPYARD_DATA_DIR=/app/data \
    PYTHONPATH=/app/src/shared:/app/src/solver

WORKDIR /app

COPY src/solver/requirements.txt /app/src/solver/requirements.txt
RUN pip install --no-cache-dir -r /app/src/solver/requirements.txt

COPY src/shared/shipyard_common /app/src/shared/shipyard_common
COPY src/solver/shipyard_solver /app/src/solver/shipyard_solver

RUN useradd --create-home --uid 10001 shipyard
USER 10001

EXPOSE 8083
CMD ["python", "-m", "uvicorn", "shipyard_solver.app:app", "--host", "0.0.0.0", "--port", "8083", "--proxy-headers", "--forwarded-allow-ips", "*"]
