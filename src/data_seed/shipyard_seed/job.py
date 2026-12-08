"""Steps of the data seeding jobs (Specification/08-infrastructure.md §3.11, DATA-01, SEC-10).

``SEED_TARGET`` selects the job:

- ``tower`` (``caj-seed-tower``, identity ``id-seed-tower``): restore the operational Cosmos DB containers from
  ``data/seed`` and apply the SQL ledger schema plus the database user of ``id-commit-api``;
- ``enclave`` (``caj-seed-enclave``, identity ``id-seed-enclave``): upload the enclave documents that the postdeploy
  hook passes in ``SEED_ENCLAVE_DOCUMENTS`` (``documents.py``).

The data services have no open public endpoint: their network security perimeters admit only managed identities of
this subscription, so the job reaches them with its own identity (08 §3.10). Each step retries for up to 10 minutes
while data-plane role assignments and perimeter associations take effect, logs one line ``[seed] <step>: <result>``
and the process exits non-zero when a step fails, so the job execution fails and the hook reports it.
"""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from shipyard_seed import documents, ledger
from shipyard_seed.ledger import SeedError

RETRY_TIMEOUT_SECONDS = 600.0
TOWER_SETTINGS: tuple[str, ...] = (
    "AZURE_CLIENT_ID",
    "COSMOS_ENDPOINT",
    "COSMOS_DATABASE",
    "SQL_SERVER",
    "SQL_DATABASE",
    "COMMIT_API_IDENTITY_NAME",
    "COMMIT_API_CLIENT_ID",
)
ENCLAVE_SETTINGS: tuple[str, ...] = ("AZURE_CLIENT_ID", "ENCLAVE_BLOB_ENDPOINT", documents.ENVIRONMENT_VARIABLE)
# Messages of failures that end once role assignments, perimeter associations, the SQL administrator or the database
# are ready. mssql-python reports SQLSTATE texts and the server message, not the SQL error number: a login failure
# (18456) arrives as "Driver Error: Invalid authorization specification; DDBC Error: [Microsoft][SQL Server]Login failed
# for user ...". Cosmos DB and Storage reject requests outside the perimeter with HTTP 403.
_TRANSIENT_MESSAGES = (
    "Login failed for user",  # 18456: the Microsoft Entra administrator is not effective yet
    "network security perimeter denied",  # 42118: the perimeter association is not effective yet
    "Invalid authorization specification",  # SQLSTATE 28000 of the same failures
    "is not currently available",  # 40613: the database is starting
    "AuthorizationPermissionMismatch",
    "AuthorizationFailure",
)


def log(step: str, result: str) -> None:
    print(f"[seed] {step}: {result}", flush=True)


def data_dir(env: Mapping[str, str]) -> Path:
    """``SHIPYARD_DATA_DIR`` (``/app/data`` in the image), else the repository's ``data`` folder."""
    configured = (env.get("SHIPYARD_DATA_DIR") or "").strip()
    return Path(configured) if configured else Path(__file__).resolve().parents[3] / "data"


def short_error(error: BaseException, limit: int = 300) -> str:
    text = " ".join(str(error).split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def status_code_of(error: BaseException) -> int | None:
    status = getattr(error, "status_code", None)
    if status is None:
        status = getattr(getattr(error, "response", None), "status_code", None)
    return status if isinstance(status, int) else None


def is_retryable(error: BaseException) -> bool:
    """HTTP 401/403 while data-plane roles or perimeter associations propagate, or an SQL login/database not ready."""
    if status_code_of(error) in (401, 403):
        return True
    text = str(error)
    return any(message in text for message in _TRANSIENT_MESSAGES)


def retry[T](
    step: str,
    action: Callable[[], T],
    *,
    retryable: Callable[[BaseException], bool] = is_retryable,
    timeout: float = RETRY_TIMEOUT_SECONDS,
    first_delay: float = 10.0,
    max_delay: float = 60.0,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> T:
    """Run ``action``; retry retryable failures with exponential backoff until ``timeout`` seconds have passed."""
    deadline = clock() + timeout
    delay = first_delay
    while True:
        try:
            return action()
        except Exception as error:
            remaining = deadline - clock()
            if not retryable(error) or remaining <= 0:
                raise
            wait = min(delay, max_delay, remaining)
            log(step, f"not ready yet ({short_error(error, 160)}); retrying in {wait:.0f}s")
            sleep(wait)
            delay = min(delay * 2, max_delay)


def managed_identity(env: Mapping[str, str]) -> Any:
    """The job's user-assigned managed identity (``AZURE_CLIENT_ID``)."""
    from azure.identity import ManagedIdentityCredential

    return ManagedIdentityCredential(client_id=env["AZURE_CLIENT_ID"].strip())


# ---------------------------------------------------------------------------------------------------------------------
# Tower: Cosmos DB and the SQL ledger
# ---------------------------------------------------------------------------------------------------------------------


def seed_cosmos(env: Mapping[str, str], credential: Any, store_factory: Callable[[], Any] | None = None) -> str:
    from shipyard_common import store

    cosmos = (
        store_factory()
        if store_factory
        else store.CosmosStore(env["COSMOS_ENDPOINT"], env["COSMOS_DATABASE"], token_credential=credential)
    )
    counts = store.reseed(cosmos, data_dir(env) / "seed")
    return (
        f"{sum(counts.values())} documents in {len(counts)} operational containers of {env['COSMOS_DATABASE']} "
        "(baseline restored)"
    )


def connect_sql(connection_string: str, credential: Any) -> Any:
    """``mssql_python.connect`` with an Entra token of the job identity (``token_provider=``)."""
    import mssql_python

    return mssql_python.connect(connection_string, autocommit=True, timeout=30, token_provider=credential)


def _first_value(cursor: Any) -> Any:
    try:
        row = cursor.fetchone()
    except Exception:
        return None
    return row[0] if row else None


def setup_sql_ledger(
    env: Mapping[str, str],
    credential: Any,
    *,
    connect: Callable[[str, Any], Any] = connect_sql,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    identity_name = ledger.validate_identity_name(env["COMMIT_API_IDENTITY_NAME"].strip())
    sid = ledger.sql_sid_literal(env["COMMIT_API_CLIENT_ID"].strip())
    batches = ledger.split_sql_batches((data_dir(env) / "sql" / "001_ledger.sql").read_text(encoding="utf-8"))
    connection_string = ledger.connection_string(env["SQL_SERVER"].strip(), env["SQL_DATABASE"].strip())

    def apply() -> tuple[str, Any]:
        # Every batch is idempotent, so a transient failure repeats the whole block on a new connection.
        connection = connect(connection_string, credential)
        try:
            cursor = connection.cursor()
            for batch in batches:
                cursor.execute(batch, use_prepare=False)
            # mssql-python runs a parameterized statement only through SQLPrepare: use_prepare=False raises
            # "Cannot execute unprepared statement". Statements without parameters always use SQLExecDirect.
            cursor.execute(ledger.COMMIT_API_USER_SQL, identity_name, sid)
            user_action = _first_value(cursor) or "granted"
            cursor.execute(ledger.LEDGER_STATUS_SQL, use_prepare=False)
            return user_action, cursor.fetchone()
        finally:
            connection.close()

    user_action, status = retry("sql ledger", apply, sleep=sleep, clock=clock)
    if not status:
        raise SeedError("ledger.ScheduleLedger does not exist after running data/sql/001_ledger.sql")
    return (
        f"data/sql/001_ledger.sql applied ({len(batches)} batches); ledger.ScheduleLedger {status[0]} with "
        f"{status[1]} rows; database user [{identity_name}] {user_action}, SELECT and INSERT granted"
    )


# ---------------------------------------------------------------------------------------------------------------------
# Enclave: Blob Storage
# ---------------------------------------------------------------------------------------------------------------------


def upload_enclave_documents(env: Mapping[str, str], credential: Any, service: Any = None) -> str:
    from azure.storage.blob import ContentSettings

    items = documents.decode_documents(env[documents.ENVIRONMENT_VARIABLE])
    if service is None:
        from azure.storage.blob import BlobServiceClient

        service = BlobServiceClient(env["ENCLAVE_BLOB_ENDPOINT"], credential=credential)
    for item in items:
        blob = service.get_blob_client(item.container, item.blob)
        blob.upload_blob(item.data, overwrite=True, content_settings=ContentSettings(content_type=item.content_type))
    containers = sorted({item.container for item in items})
    return f"{len(items)} files uploaded to {', '.join(containers)} (overwrite)"


# ---------------------------------------------------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------------------------------------------------


def steps(target: str, env: Mapping[str, str], credential: Any) -> list[tuple[str, Callable[[], str]]]:
    if target == "tower":
        return [
            ("cosmos seed", lambda: retry("cosmos seed", lambda: seed_cosmos(env, credential))),
            ("sql ledger", lambda: setup_sql_ledger(env, credential)),
        ]
    if target == "enclave":
        return [
            ("enclave storage", lambda: retry("enclave storage", lambda: upload_enclave_documents(env, credential)))
        ]
    raise SeedError(f"SEED_TARGET must be tower or enclave, got {target!r}")


def run_step(name: str, action: Callable[[], str]) -> bool:
    try:
        result = action()
    except SeedError as error:
        log(name, f"FAILED - {error}")
        return False
    except Exception as error:
        log(name, f"FAILED - {type(error).__name__}: {short_error(error, 800)}")
        return False
    log(name, result)
    return True


def run(env: Mapping[str, str], credential: Any = None) -> bool:
    target = (env.get("SEED_TARGET") or "").strip()
    required = {"tower": TOWER_SETTINGS, "enclave": ENCLAVE_SETTINGS}.get(target)
    if required is None:
        log("seed", f"FAILED - SEED_TARGET must be tower or enclave, got {target!r}")
        return False
    missing = [name for name in required if not (env.get(name) or "").strip()]
    if missing:
        log(target, f"FAILED - missing environment variables {', '.join(missing)}")
        return False
    if credential is None:
        credential = managed_identity(env)
    failed = [name for name, action in steps(target, env, credential) if not run_step(name, action)]
    log(target, f"FAILED steps: {', '.join(failed)}" if failed else "all steps succeeded")
    return not failed


def main() -> int:
    return 0 if run(os.environ) else 1


if __name__ == "__main__":
    sys.exit(main())
