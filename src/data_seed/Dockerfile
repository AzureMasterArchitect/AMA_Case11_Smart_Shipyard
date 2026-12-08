# Data seeding job (component C23): runs as a Container Apps job in the tower and enclave environments and reaches the
# data services with its managed identity through their network security perimeters. Build context: repository root.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SHIPYARD_DATA_DIR=/app/data \
    PYTHONPATH=/app/src/shared:/app/src/data_seed

WORKDIR /app

# Native libraries of the mssql-python driver on Debian (libltdl, Kerberos/GSSAPI).
RUN apt-get update \
    && apt-get install -y --no-install-recommends libltdl7 libkrb5-3 libgssapi-krb5-2 \
    && rm -rf /var/lib/apt/lists/*

COPY src/data_seed/requirements.txt /app/src/data_seed/requirements.txt
RUN pip install --no-cache-dir -r /app/src/data_seed/requirements.txt

# Tower seed data and the ledger DDL only. The enclave documents never enter an image (SEC-05); the postdeploy hook
# passes them to one execution of the enclave job.
COPY data/seed /app/data/seed
COPY data/sql /app/data/sql
COPY src/shared/shipyard_common /app/src/shared/shipyard_common
COPY src/data_seed/shipyard_seed /app/src/data_seed/shipyard_seed

RUN useradd --create-home --uid 10001 shipyard
USER 10001

CMD ["python", "-m", "shipyard_seed"]
