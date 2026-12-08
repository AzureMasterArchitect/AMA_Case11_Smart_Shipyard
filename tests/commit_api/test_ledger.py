"""Append-only schedule ledger: local SQLite variant and the Azure SQL access code (05 section 3, DATA-03)."""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import mssql_python
import pytest
from commit_api.ledger import (
    SELECT_COLUMNS,
    LedgerConflict,
    SqliteLedger,
    SqlLedger,
    canonical_json,
    payload_hash,
)
from shipyard_common.contracts import LedgerRow

RUN_ID = "run-20261109-093000-ab12"


def make_row(entry_type: str = "PROPOSAL", run_id: str = RUN_ID, **updates: Any) -> LedgerRow:
    payload = canonical_json({"entry": entry_type, "runId": run_id})
    values = {
        "run_id": run_id,
        "entry_type": entry_type,
        "hull_id": "H-2601",
        "change_order_id": "CO-117",
        "proposal_id": "prop-" + run_id.removeprefix("run-"),
        "option_id": "OPT-1",
        "actor_type": "agent" if entry_type == "PROPOSAL" else "user",
        "actor_id": "orchestrator",
        "actor_name": "orchestrator",
        "payload_hash": payload_hash(payload),
        "payload": payload,
        "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736",
    }
    return LedgerRow(**{**values, **updates})


@pytest.fixture
def sqlite_ledger(tmp_path: Path) -> SqliteLedger:
    return SqliteLedger(tmp_path / "nested" / "ledger.db")


def test_payload_hash_is_sha256_of_the_canonical_json() -> None:
    """Covers: DATA-03 (VAL-U10)."""
    payload = {"b": [1, 2], "a": {"z": None, "y": "Ä"}}

    canonical = canonical_json(payload)

    assert canonical == '{"a":{"y":"\\u00c4","z":null},"b":[1,2]}'
    assert payload_hash(canonical) == hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    assert len(payload_hash(canonical)) == 64


def test_sqlite_ledger_appends_rows_in_one_transaction(sqlite_ledger: SqliteLedger) -> None:
    """Covers: DATA-03, FR-15 (VAL-U10)."""
    sqlite_ledger.insert([make_row("PROPOSAL"), make_row("APPROVAL"), make_row("COMMIT")])
    sqlite_ledger.insert(
        [make_row("PROPOSAL", "run-20261109-100000-cd34"), make_row("REJECTION", "run-20261109-100000-cd34")]
    )

    rows = sqlite_ledger.rows(RUN_ID)

    assert [r.entry_type for r in rows] == ["PROPOSAL", "APPROVAL", "COMMIT"]
    assert [r.entry_id for r in rows] == [1, 2, 3]
    assert [(r.ledger_transaction_id, r.ledger_sequence_number) for r in rows] == [(1, 0), (1, 1), (1, 2)]
    other = sqlite_ledger.rows("run-20261109-100000-cd34")
    assert [(r.ledger_transaction_id, r.ledger_sequence_number) for r in other] == [(2, 0), (2, 1)]
    for row in rows:
        assert row.created_at_utc is not None and row.created_at_utc.tzinfo == UTC
        assert abs((datetime.now(UTC) - row.created_at_utc).total_seconds()) < 60
        assert row.payload_hash == payload_hash(row.payload)
    assert sqlite_ledger.rows("run-20990101-000000-ffff") == []


def test_sqlite_ledger_is_append_only(sqlite_ledger: SqliteLedger) -> None:
    """Covers: DATA-03 (VAL-U10, VAL-C08)."""
    sqlite_ledger.insert([make_row("PROPOSAL")])
    conn = sqlite_ledger.connect()
    try:
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            conn.execute("UPDATE ScheduleLedger SET ActorName = 'tampered'")
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            conn.execute("DELETE FROM ScheduleLedger")
    finally:
        conn.close()
    assert [r.actor_name for r in sqlite_ledger.rows(RUN_ID)] == ["orchestrator"]


def test_sqlite_unique_violation_is_a_conflict_and_rolls_back_the_batch(sqlite_ledger: SqliteLedger) -> None:
    """Covers: DATA-03, FR-12 (VAL-U10)."""
    sqlite_ledger.insert([make_row("PROPOSAL")])

    with pytest.raises(LedgerConflict):
        sqlite_ledger.insert([make_row("APPROVAL"), make_row("PROPOSAL"), make_row("COMMIT")])

    assert [r.entry_type for r in sqlite_ledger.rows(RUN_ID)] == ["PROPOSAL"]


def test_sqlite_check_constraints_are_errors_not_conflicts(sqlite_ledger: SqliteLedger) -> None:
    """Covers: DATA-03 (VAL-U10)."""
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        sqlite_ledger.insert([make_row("PROPOSAL", payload_hash="abc")])
    assert sqlite_ledger.rows(RUN_ID) == []


def test_sqlite_ledger_reopens_an_existing_database(tmp_path: Path) -> None:
    """Covers: DATA-03 (VAL-U10)."""
    path = tmp_path / "ledger.db"
    SqliteLedger(path).insert([make_row("PROPOSAL")])

    reopened = SqliteLedger(path)
    reopened.insert([make_row("APPROVAL")])

    assert [(r.entry_type, r.ledger_transaction_id) for r in reopened.rows(RUN_ID)] == [
        ("PROPOSAL", 1),
        ("APPROVAL", 2),
    ]


class FakeCursor:
    def __init__(self, connection: FakeConnection) -> None:
        self.connection = connection

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        self.connection.executed.append((sql, params))
        if self.connection.error is not None and len(self.connection.executed) == 2:
            raise self.connection.error

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self.connection.result)


class FakeConnection:
    def __init__(self, result: list[tuple[Any, ...]] | None = None, error: Exception | None = None) -> None:
        self.result = result or []
        self.error = error
        self.executed: list[tuple[str, tuple[Any, ...]]] = []
        self.commits = self.rollbacks = 0
        self.closed = False

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def fake_sql(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {"connection": FakeConnection(), "calls": []}

    def connect(connection_string: str, **kwargs: Any) -> FakeConnection:
        state["calls"].append((connection_string, kwargs))
        return state["connection"]

    monkeypatch.setattr(mssql_python, "connect", connect)
    return state


def test_sql_ledger_connects_with_an_entra_token_provider(fake_sql: dict[str, Any]) -> None:
    """Covers: SEC-01, DATA-03 (VAL-U10)."""
    token_credential = object()
    ledger = SqlLedger("sql-shipyard.database.windows.net", "shipyard-ledger", token_credential)

    assert ledger.rows(RUN_ID) == []

    connection_string, kwargs = fake_sql["calls"][0]
    assert connection_string == (
        "Server=tcp:sql-shipyard.database.windows.net,1433;Database=shipyard-ledger;"
        "Encrypt=yes;TrustServerCertificate=no"
    )
    assert kwargs["token_provider"] is token_credential
    assert "password" not in connection_string.lower()
    assert fake_sql["connection"].closed


def test_sql_ledger_reads_explicit_columns_including_ledger_metadata(fake_sql: dict[str, Any]) -> None:
    """Covers: FR-15, DATA-03 (VAL-U10)."""
    row = make_row("COMMIT")
    fake_sql["connection"].result = [
        (
            7,
            row.run_id,
            row.entry_type,
            row.hull_id,
            row.change_order_id,
            row.proposal_id,
            row.option_id,
            row.actor_type,
            row.actor_id,
            row.actor_name,
            row.payload_hash,
            row.payload,
            row.trace_id,
            datetime(2026, 11, 9, 9, 45, 1, 123000),  # DATETIME2 comes back naive (UTC)
            1201,
            2,
        )
    ]

    (read,) = SqlLedger("srv.database.windows.net", "shipyard-ledger", object()).rows(RUN_ID)

    sql, params = fake_sql["connection"].executed[0]
    assert sql.startswith(f"SELECT {', '.join(SELECT_COLUMNS)} FROM ledger.ScheduleLedger")
    assert "ledger_start_transaction_id, ledger_start_sequence_number" in sql
    assert sql.endswith("WHERE RunId = ? ORDER BY EntryId")
    assert params == (RUN_ID,)
    assert read.entry_id == 7
    assert read.created_at_utc == datetime(2026, 11, 9, 9, 45, 1, 123000, tzinfo=UTC)
    assert (read.ledger_transaction_id, read.ledger_sequence_number) == (1201, 2)
    assert read.model_dump(
        exclude={"entry_id", "created_at_utc", "ledger_transaction_id", "ledger_sequence_number"}
    ) == (row.model_dump(exclude={"entry_id", "created_at_utc", "ledger_transaction_id", "ledger_sequence_number"}))
    assert read.dump()["ledgerTransactionId"] == 1201


def test_sql_ledger_inserts_all_rows_then_commits_once(fake_sql: dict[str, Any]) -> None:
    """Covers: FR-12, DATA-03 (VAL-U10)."""
    rows = [make_row("PROPOSAL"), make_row("APPROVAL"), make_row("COMMIT")]

    SqlLedger("srv.database.windows.net", "shipyard-ledger", object()).insert(rows)

    connection = fake_sql["connection"]
    assert len(connection.executed) == 3
    for (sql, params), row in zip(connection.executed, rows, strict=True):
        assert sql.startswith("INSERT INTO ledger.ScheduleLedger (RunId, EntryType, HullId")
        assert params[:2] == (RUN_ID, row.entry_type)
        assert params[-3:] == (row.payload_hash, row.payload, row.trace_id)
    assert (connection.commits, connection.rollbacks, connection.closed) == (1, 0, True)


def test_sql_unique_violation_rolls_back_and_signals_a_conflict(fake_sql: dict[str, Any]) -> None:
    """Covers: FR-12, DATA-03 (VAL-U10)."""
    fake_sql["connection"].error = mssql_python.IntegrityError(
        "Integrity constraint violation",
        "Violation of UNIQUE KEY constraint 'UQ_ScheduleLedger_Run_Entry'. Cannot insert duplicate key.",
    )

    with pytest.raises(LedgerConflict):
        SqlLedger("srv.database.windows.net", "shipyard-ledger", object()).insert(
            [make_row("PROPOSAL"), make_row("APPROVAL")]
        )

    assert (fake_sql["connection"].commits, fake_sql["connection"].rollbacks) == (0, 1)


def test_sql_other_integrity_errors_are_not_conflicts(fake_sql: dict[str, Any]) -> None:
    """Covers: DATA-03 (VAL-U10)."""
    fake_sql["connection"].error = mssql_python.IntegrityError(
        "Integrity constraint violation", "The INSERT statement conflicted with the CHECK constraint."
    )

    with pytest.raises(mssql_python.IntegrityError):
        SqlLedger("srv.database.windows.net", "shipyard-ledger", object()).insert(
            [make_row("PROPOSAL"), make_row("APPROVAL")]
        )

    assert fake_sql["connection"].rollbacks == 1


def test_sql_ledger_requires_a_server() -> None:
    """Covers: DATA-03 (VAL-U10)."""
    with pytest.raises(ValueError, match="SQL_SERVER"):
        SqlLedger("", "shipyard-ledger")
