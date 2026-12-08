"""``shipyard_seed.job``: the steps of the tower and enclave seeding jobs, offline with fakes (08 §3.11).

The jobs seed the data because Cosmos DB, Azure SQL and the enclave storage admit only managed identities of the
subscription (SEC-10). Azure SDK clients run unchanged on a fake ``requests`` adapter
(``tests.infra.support.sdk_transport``).
"""

from __future__ import annotations

import functools
from pathlib import Path
from typing import Any

import pytest
from shipyard_common import store
from shipyard_seed import documents, job, ledger

from tests.infra.support import REPO_ROOT, FakeCredential, load_hook, sdk_transport

SEED_DIR = REPO_ROOT / "data" / "seed"
TOWER_ENV = {
    "SEED_TARGET": "tower",
    "AZURE_CLIENT_ID": "00000000-0000-4000-8000-0000000000d4",
    "COSMOS_ENDPOINT": "https://cosmos-demo.documents.azure.com:443/",
    "COSMOS_DATABASE": "shipyard",
    "SQL_SERVER": "sql-abc.database.windows.net",
    "SQL_DATABASE": "shipyard-ledger",
    "COMMIT_API_IDENTITY_NAME": "id-commit-api-abc",
    "COMMIT_API_CLIENT_ID": "01234567-89ab-cdef-0123-456789abcdef",
}
# Messages as mssql-python 1.16 raises them (SQLSTATE text, server message, no SQL error number).
LOGIN_FAILED = (
    "Driver Error: Invalid authorization specification; DDBC Error: [Microsoft][SQL Server]Login failed for user "
    "'<token-identified principal>'."
)
DATABASE_STARTING = (
    "Driver Error: Client unable to establish connection; DDBC Error: [Microsoft][SQL Server]Database "
    "'shipyard-ledger' on server 'sql-abc' is not currently available. Please retry the connection later."
)
PERIMETER_DENIED = (
    "Driver Error: Client unable to establish connection; DDBC Error: [Microsoft][SQL Server]Login failed because the "
    "network security perimeter denied inbound access."
)
SYNTAX_ERROR = "Driver Error: Syntax error or access violation; DDBC Error: [Microsoft][SQL Server]Incorrect syntax"


def no_sleep(seconds: float) -> None:
    raise AssertionError(f"unexpected sleep of {seconds}s")


def _enclave_documents_value() -> tuple[str, list[Any]]:
    """The value that the postdeploy hook passes for the files of ``data/enclave``."""
    targets = load_hook("hooklib").enclave_blob_targets()
    value = documents.encode_documents(
        documents.Document(target.container, target.blob, target.content_type, target.path.read_bytes())
        for target in targets
    )
    return value, targets


# ---------------------------------------------------------------------------------------------------------------------
# Tower: Cosmos DB
# ---------------------------------------------------------------------------------------------------------------------


def test_seed_cosmos_restores_the_operational_baseline(tmp_path: Path) -> None:
    """Covers: DATA-01, DATA-02, DEP-04 (VAL-C01, VAL-U11)."""
    local = store.LocalJsonStore(tmp_path / "state", SEED_DIR)
    kept = next(name for name in store.CONTAINERS if name not in store.OPERATIONAL_CONTAINERS)
    partition = store.CONTAINERS[kept].lstrip("/")
    kept_doc = {"id": "kept-1", partition: "kept-1"}
    local.replace_all(kept, [kept_doc])
    local.replace_all("permits", [])
    expected = {name: len(store.load_seed(SEED_DIR, name)) for name in store.OPERATIONAL_CONTAINERS}
    message = (
        f"{sum(expected.values())} documents in {len(expected)} operational containers of shipyard (baseline restored)"
    )

    assert job.seed_cosmos(TOWER_ENV, FakeCredential(), store_factory=lambda: local) == message
    assert len(local.list("permits")) == expected["permits"] > 0
    assert local.list(kept) == [kept_doc], "proposals, runs and checkpoints are kept"
    assert job.seed_cosmos(TOWER_ENV, FakeCredential(), store_factory=lambda: local) == message

    image_data = tmp_path / "image-data"
    (image_data / "seed").mkdir(parents=True)
    (image_data / "seed" / "permits.json").write_text("[]", encoding="utf-8")
    assert job.data_dir({"SHIPYARD_DATA_DIR": str(image_data)}) == image_data
    assert job.data_dir({}) == REPO_ROOT / "data"


# ---------------------------------------------------------------------------------------------------------------------
# Tower: SQL ledger
# ---------------------------------------------------------------------------------------------------------------------


class FakeCursor:
    def __init__(self, connection: FakeConnection) -> None:
        self.connection = connection
        self.row: Any = None

    def execute(self, operation: str, *parameters: Any, use_prepare: bool = True) -> FakeCursor:
        self.connection.executed.append((operation, parameters, use_prepare))
        if parameters and not use_prepare:
            # As mssql-python 1.16 (ddbc_bindings): parameters are bound only to a prepared statement.
            raise RuntimeError("Cannot execute unprepared statement")
        if self.connection.fail_on and self.connection.fail_on in operation:
            raise RuntimeError(self.connection.error)
        self.row = self.connection.rows.get(operation)
        return self

    def fetchone(self) -> Any:
        return self.row


class FakeConnection:
    """The subset of ``mssql_python.Connection`` used by the job."""

    def __init__(self, rows: dict[str, Any], fail_on: str | None = None, error: str = SYNTAX_ERROR) -> None:
        self.rows = rows
        self.fail_on = fail_on
        self.error = error
        self.executed: list[tuple[str, tuple[Any, ...], bool]] = []
        self.closed = False

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)

    def close(self) -> None:
        self.closed = True


def test_setup_sql_ledger_applies_the_ddl_and_grants_the_commit_api() -> None:
    """Covers: DATA-01, DATA-03, SEC-02, SEC-10 (VAL-C01, VAL-C08)."""
    connection = FakeConnection(
        {ledger.COMMIT_API_USER_SQL: ("created",), ledger.LEDGER_STATUS_SQL: ("APPEND_ONLY_LEDGER_TABLE", 0)}
    )
    credential = FakeCredential()
    attempts: list[tuple[str, Any]] = []

    def connect(connection_string: str, token_provider: Any) -> FakeConnection:
        attempts.append((connection_string, token_provider))
        if len(attempts) == 1:
            raise RuntimeError(LOGIN_FAILED)  # the Entra administrator is not effective yet
        return connection

    sleeps: list[float] = []
    result = job.setup_sql_ledger(TOWER_ENV, credential, connect=connect, sleep=sleeps.append, clock=lambda: 0.0)

    assert result == (
        "data/sql/001_ledger.sql applied (2 batches); ledger.ScheduleLedger APPEND_ONLY_LEDGER_TABLE with 0 rows; "
        "database user [id-commit-api-abc] created, SELECT and INSERT granted"
    )
    connection_string = (
        "Server=tcp:sql-abc.database.windows.net,1433;Database=shipyard-ledger;Encrypt=yes;TrustServerCertificate=no"
    )
    assert attempts == [(connection_string, credential)] * 2, "the perimeter keeps the public host name"
    assert sleeps == [10.0]
    assert connection.closed
    batches = ledger.split_sql_batches((REPO_ROOT / "data" / "sql" / "001_ledger.sql").read_text(encoding="utf-8"))
    assert connection.executed == [(batch, (), False) for batch in batches] + [
        (ledger.COMMIT_API_USER_SQL, ("id-commit-api-abc", "0x67452301AB89EFCD0123456789ABCDEF"), True),
        (ledger.LEDGER_STATUS_SQL, (), False),
    ]


def test_setup_sql_ledger_closes_the_connection_and_validates_first() -> None:
    """Covers: DATA-01, SEC-02, DEP-04 (VAL-C06)."""
    rows = {ledger.COMMIT_API_USER_SQL: ("unchanged",), ledger.LEDGER_STATUS_SQL: ("APPEND_ONLY_LEDGER_TABLE", 3)}
    starting = FakeConnection(rows, fail_on="CREATE SCHEMA", error=DATABASE_STARTING)
    ready = FakeConnection(rows)
    connections = iter([starting, ready])
    sleeps: list[float] = []
    result = job.setup_sql_ledger(
        TOWER_ENV,
        FakeCredential(),
        connect=lambda cs, credential: next(connections),
        sleep=sleeps.append,
        clock=lambda: 0.0,
    )
    assert result.endswith("with 3 rows; database user [id-commit-api-abc] unchanged, SELECT and INSERT granted")
    assert starting.closed and ready.closed and sleeps == [10.0], "the whole idempotent block is retried"

    broken = FakeConnection({}, fail_on="CREATE TABLE")
    with pytest.raises(RuntimeError, match="Incorrect syntax"):
        job.setup_sql_ledger(
            TOWER_ENV, FakeCredential(), connect=lambda cs, credential: broken, sleep=no_sleep, clock=lambda: 0.0
        )
    assert broken.closed

    missing_table = FakeConnection({ledger.COMMIT_API_USER_SQL: ("unchanged",)})
    with pytest.raises(ledger.SeedError, match="does not exist"):
        job.setup_sql_ledger(TOWER_ENV, FakeCredential(), connect=lambda cs, credential: missing_table)

    connects: list[str] = []
    with pytest.raises(ledger.SeedError, match="COMMIT_API_IDENTITY_NAME"):
        job.setup_sql_ledger(
            {**TOWER_ENV, "COMMIT_API_IDENTITY_NAME": "x]; DROP TABLE ledger.ScheduleLedger; --"},
            FakeCredential(),
            connect=lambda cs, credential: connects.append(cs),
        )
    assert connects == []

    ticks = iter([0.0, 0.0, 700.0])

    def never(cs: str, credential: Any) -> Any:
        raise RuntimeError(LOGIN_FAILED)

    with pytest.raises(RuntimeError, match="Login failed for user"):
        job.setup_sql_ledger(
            TOWER_ENV, FakeCredential(), connect=never, sleep=lambda s: None, clock=lambda: next(ticks)
        )


def test_retry_classification_covers_role_and_administrator_propagation() -> None:
    """Covers: DATA-01, DEP-04, SEC-10 (VAL-C01, VAL-C06)."""

    class AzureCoreError(Exception):
        def __init__(self, status_code: int) -> None:
            super().__init__(f"HTTP {status_code}")
            self.status_code = status_code

    assert job.is_retryable(AzureCoreError(403))
    assert job.is_retryable(AzureCoreError(401))
    assert job.is_retryable(RuntimeError(LOGIN_FAILED))
    assert job.is_retryable(RuntimeError(DATABASE_STARTING))
    assert job.is_retryable(RuntimeError(PERIMETER_DENIED)), "42118 whatever SQLSTATE the driver reports"
    assert job.is_retryable(RuntimeError("Driver Error: Invalid authorization specification"))
    assert job.is_retryable(RuntimeError("ErrorCode:AuthorizationPermissionMismatch"))
    assert not job.is_retryable(AzureCoreError(404))
    assert not job.is_retryable(RuntimeError(SYNTAX_ERROR))
    assert not job.is_retryable(ledger.SeedError("bad identity"))

    sleeps: list[float] = []
    calls: list[int] = []

    def flaky() -> str:
        calls.append(1)
        if len(calls) < 4:
            raise AzureCoreError(403)
        return "ok"

    assert job.retry("cosmos seed", flaky, sleep=sleeps.append, clock=lambda: 0.0) == "ok"
    assert sleeps == [10.0, 20.0, 40.0]


# ---------------------------------------------------------------------------------------------------------------------
# Enclave: Blob Storage
# ---------------------------------------------------------------------------------------------------------------------


def test_upload_enclave_documents_overwrites_the_blobs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers: DATA-01, SEC-05, SEC-10, DEP-04 (VAL-C01, VAL-C06)."""
    blob_module = pytest.importorskip("azure.storage.blob")
    transport, sent = sdk_transport(lambda request: (201, None))
    monkeypatch.setattr(
        blob_module, "BlobServiceClient", functools.partial(blob_module.BlobServiceClient, transport=transport)
    )
    value, targets = _enclave_documents_value()
    env = {"ENCLAVE_BLOB_ENDPOINT": "https://stencdemo.blob.core.windows.net/", documents.ENVIRONMENT_VARIABLE: value}
    credential = FakeCredential()

    result = job.upload_enclave_documents(env, credential)

    assert result == "8 files uploaded to change-orders, design-extracts, reference (overwrite)"
    by_path = {f"/{target.container}/{target.blob}": target for target in targets}
    assert [request.path for request in sent] == list(by_path)
    for request in sent:
        target = by_path[request.path]
        assert request.method == "PUT"
        assert request.headers["x-ms-blob-type"] == "BlockBlob"
        assert request.headers["x-ms-blob-content-type"] == target.content_type
        assert "If-None-Match" not in request.headers, "overwrite=True"
        assert request.headers["Authorization"].startswith("Bearer ")
        assert request.body == target.path.read_bytes()
    assert set(credential.scopes) == {("https://storage.azure.com/.default",)}

    with pytest.raises(documents.DocumentError):
        job.upload_enclave_documents({**env, documents.ENVIRONMENT_VARIABLE: "garbage"}, credential)
    assert len(sent) == len(targets), "nothing is uploaded from a malformed value"


# ---------------------------------------------------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------------------------------------------------


def test_run_selects_the_steps_of_the_target(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers: DATA-01, SEC-10, DEP-01 (VAL-C01)."""
    called: list[str] = []

    def step(name: str, error: str | None = None) -> Any:
        def action(env: Any, credential: Any, **_: Any) -> str:
            called.append(name)
            if error:
                raise ledger.SeedError(error)
            return f"{name} done"

        return action

    monkeypatch.setattr(job, "seed_cosmos", step("cosmos", "container missing"))
    monkeypatch.setattr(job, "setup_sql_ledger", step("sql"))
    monkeypatch.setattr(job, "upload_enclave_documents", step("enclave"))

    assert not job.run(TOWER_ENV, credential=FakeCredential())
    assert called == ["cosmos", "sql"], "a failed step does not stop the next one"
    out = capsys.readouterr().out.splitlines()
    assert out == [
        "[seed] cosmos seed: FAILED - container missing",
        "[seed] sql ledger: sql done",
        "[seed] tower: FAILED steps: cosmos seed",
    ]

    called.clear()
    enclave_env = {"SEED_TARGET": "enclave", "AZURE_CLIENT_ID": "c", "ENCLAVE_BLOB_ENDPOINT": "https://x/"}
    assert job.run({**enclave_env, documents.ENVIRONMENT_VARIABLE: "v"}, credential=FakeCredential())
    assert called == ["enclave"]
    assert capsys.readouterr().out.splitlines()[-1] == "[seed] enclave: all steps succeeded"

    assert not job.run(enclave_env, credential=FakeCredential())
    assert "[seed] enclave: FAILED - missing environment variables SEED_ENCLAVE_DOCUMENTS" in capsys.readouterr().out
    assert not job.run({**TOWER_ENV, "SEED_TARGET": "partners"}, credential=FakeCredential())
    assert "SEED_TARGET must be tower or enclave, got 'partners'" in capsys.readouterr().out
    assert called == ["enclave"], "nothing runs without the settings of the target"

    monkeypatch.setattr(job, "run", lambda env: True)
    assert job.main() == 0
    monkeypatch.setattr(job, "run", lambda env: False)
    assert job.main() == 1
