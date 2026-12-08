"""Append-only schedule ledger (Specification/05-data-model-and-mock-data.md section 3, DATA-03).

* ``SqlLedger``: the Azure SQL ledger table ``ledger.ScheduleLedger`` (``LEDGER = ON (APPEND_ONLY = ON)``), reached
  with ``mssql_python`` and a Microsoft Entra token of the function app's managed identity (no passwords, SEC-01).
* ``SqliteLedger``: the local variant (``DATA_BACKEND=local``) at ``Settings.ledger_db_path`` with the same columns,
  ``BEFORE UPDATE`` / ``BEFORE DELETE`` triggers that abort, and a local counter that emulates the hidden ledger
  columns ``ledger_start_transaction_id`` and ``ledger_start_sequence_number``.

Both insert all rows of one decision in one transaction. A unique-key violation on ``(RunId, EntryType)`` raises
``LedgerConflict``: a concurrent call won, and the caller continues as a replay.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from shipyard_common.config import credential
from shipyard_common.contracts import LedgerRow

INSERT_COLUMNS = (
    "RunId",
    "EntryType",
    "HullId",
    "ChangeOrderId",
    "ProposalId",
    "OptionId",
    "ActorType",
    "ActorId",
    "ActorName",
    "PayloadHash",
    "Payload",
    "TraceId",
)
# Explicit column list, including the hidden ledger columns (06 section 7.1).
SELECT_COLUMNS = (
    "EntryId",
    *INSERT_COLUMNS,
    "CreatedAtUtc",
    "ledger_start_transaction_id",
    "ledger_start_sequence_number",
)

SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS ScheduleLedger (
  EntryId                      INTEGER PRIMARY KEY AUTOINCREMENT,
  RunId                        TEXT NOT NULL CHECK (length(RunId) <= 80),
  EntryType                    TEXT NOT NULL CHECK (EntryType IN ('PROPOSAL', 'APPROVAL', 'REJECTION', 'COMMIT')),
  HullId                       TEXT NOT NULL CHECK (length(HullId) <= 16),
  ChangeOrderId                TEXT NOT NULL CHECK (length(ChangeOrderId) <= 16),
  ProposalId                   TEXT NOT NULL CHECK (length(ProposalId) <= 80),
  OptionId                     TEXT NULL CHECK (OptionId IS NULL OR length(OptionId) <= 16),
  ActorType                    TEXT NOT NULL CHECK (ActorType IN ('agent', 'user', 'service')),
  ActorId                      TEXT NOT NULL CHECK (length(ActorId) <= 64),
  ActorName                    TEXT NOT NULL CHECK (length(ActorName) <= 256),
  PayloadHash                  TEXT NOT NULL CHECK (length(PayloadHash) = 64),
  Payload                      TEXT NOT NULL,
  TraceId                      TEXT NULL CHECK (TraceId IS NULL OR length(TraceId) <= 64),
  CreatedAtUtc                 TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
  ledger_start_transaction_id  INTEGER NOT NULL,
  ledger_start_sequence_number INTEGER NOT NULL,
  CONSTRAINT UQ_ScheduleLedger_Run_Entry UNIQUE (RunId, EntryType)
);
CREATE TRIGGER IF NOT EXISTS TR_ScheduleLedger_NoUpdate BEFORE UPDATE ON ScheduleLedger
BEGIN
  SELECT RAISE(ABORT, 'ScheduleLedger is append-only: UPDATE is not allowed');
END;
CREATE TRIGGER IF NOT EXISTS TR_ScheduleLedger_NoDelete BEFORE DELETE ON ScheduleLedger
BEGIN
  SELECT RAISE(ABORT, 'ScheduleLedger is append-only: DELETE is not allowed');
END;
"""


def canonical_json(payload: dict[str, Any]) -> str:
    """Canonical payload JSON stored in ``Payload`` (05 section 3)."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def payload_hash(canonical: str) -> str:
    """``PayloadHash``: lowercase hex SHA-256 of the canonical payload JSON (UTF-8)."""
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class LedgerConflict(Exception):
    """A row with the same ``(RunId, EntryType)`` exists already: a concurrent call won."""


UNIQUE_CONSTRAINT = "UQ_ScheduleLedger_Run_Entry"


def _is_unique_violation(exc: Exception) -> bool:
    """Unique-key violations only; CHECK and NOT NULL failures are real errors, not a concurrent winner."""
    if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_CONSTRAINT_UNIQUE:
        return True
    text = str(exc)
    # SQLite: "UNIQUE constraint failed"; SQL Server: errors 2627/2601 ("Violation of UNIQUE KEY constraint
    # 'UQ_ScheduleLedger_Run_Entry'. Cannot insert duplicate key ...").
    return any(marker in text for marker in ("UNIQUE constraint failed", UNIQUE_CONSTRAINT, "duplicate key"))


class Ledger(Protocol):
    kind: str  # "sql" or "sqlite" (health endpoint)

    def rows(self, run_id: str) -> list[LedgerRow]: ...

    def insert(self, rows: Sequence[LedgerRow]) -> None: ...


def _insert_values(row: LedgerRow) -> tuple[Any, ...]:
    return (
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
    )


def _utc(value: Any) -> datetime | None:
    if value is None:
        return None
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _to_row(values: Sequence[Any]) -> LedgerRow:
    record = dict(zip(SELECT_COLUMNS, values, strict=True))
    return LedgerRow(
        entry_id=int(record["EntryId"]),
        run_id=record["RunId"],
        entry_type=record["EntryType"],
        hull_id=record["HullId"],
        change_order_id=record["ChangeOrderId"],
        proposal_id=record["ProposalId"],
        option_id=record["OptionId"],
        actor_type=record["ActorType"],
        actor_id=record["ActorId"],
        actor_name=record["ActorName"],
        payload_hash=str(record["PayloadHash"]).strip(),
        payload=record["Payload"],
        trace_id=record["TraceId"],
        created_at_utc=_utc(record["CreatedAtUtc"]),
        ledger_transaction_id=_int_or_none(record["ledger_start_transaction_id"]),
        ledger_sequence_number=_int_or_none(record["ledger_start_sequence_number"]),
    )


def _int_or_none(value: Any) -> int | None:
    return None if value is None else int(value)


class SqliteLedger:
    """Local append-only ledger (SQLite)."""

    kind = "sqlite"

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = self.connect()
        try:
            conn.executescript(SQLITE_DDL)
        finally:
            conn.close()

    def connect(self) -> sqlite3.Connection:
        # Autocommit mode: transactions are explicit (BEGIN IMMEDIATE ... COMMIT).
        return sqlite3.connect(self.path, timeout=30, isolation_level=None)

    def rows(self, run_id: str) -> list[LedgerRow]:
        # Constant column list, values are parameterised.
        sql = f"SELECT {', '.join(SELECT_COLUMNS)} FROM ScheduleLedger WHERE RunId = ? ORDER BY EntryId"  # noqa: S608
        conn = self.connect()
        try:
            return [_to_row(values) for values in conn.execute(sql, (run_id,)).fetchall()]
        finally:
            conn.close()

    def insert(self, rows: Sequence[LedgerRow]) -> None:
        columns = (*INSERT_COLUMNS, "ledger_start_transaction_id", "ledger_start_sequence_number")
        sql = f"INSERT INTO ScheduleLedger ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})"  # noqa: S608
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                (transaction_id,) = conn.execute(
                    "SELECT COALESCE(MAX(ledger_start_transaction_id), 0) + 1 FROM ScheduleLedger"
                ).fetchone()
                for sequence, row in enumerate(rows):
                    conn.execute(sql, (*_insert_values(row), transaction_id, sequence))
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        except sqlite3.IntegrityError as exc:
            if _is_unique_violation(exc):
                raise LedgerConflict(str(exc)) from exc
            raise
        finally:
            conn.close()


class SqlLedger:
    """Azure SQL ledger table ``ledger.ScheduleLedger`` with Microsoft Entra token authentication."""

    kind = "sql"

    def __init__(self, server: str, database: str, token_credential: Any = None, timeout_seconds: int = 30) -> None:
        if not server:
            raise ValueError("SQL_SERVER is required for the Azure SQL ledger")
        self.connection_string = f"Server=tcp:{server},1433;Database={database};Encrypt=yes;TrustServerCertificate=no"
        self._credential = token_credential
        self._timeout = timeout_seconds

    def connect(self) -> Any:
        import mssql_python

        if self._credential is None:
            # The function's user-assigned managed identity (AZURE_CLIENT_ID); the driver requests a token for
            # https://database.windows.net/.default.
            self._credential = credential()
        return mssql_python.connect(self.connection_string, token_provider=self._credential, timeout=self._timeout)

    def rows(self, run_id: str) -> list[LedgerRow]:
        sql = (
            f"SELECT {', '.join(SELECT_COLUMNS)} FROM ledger.ScheduleLedger "  # noqa: S608 - constant column list
            "WHERE RunId = ? ORDER BY EntryId"
        )
        conn = self.connect()
        try:
            cursor = conn.cursor()
            cursor.execute(sql, (run_id,))
            return [_to_row(tuple(values)) for values in cursor.fetchall()]
        finally:
            conn.close()

    def insert(self, rows: Sequence[LedgerRow]) -> None:
        import mssql_python

        sql = (
            f"INSERT INTO ledger.ScheduleLedger ({', '.join(INSERT_COLUMNS)}) "  # noqa: S608 - constant column list
            f"VALUES ({', '.join('?' for _ in INSERT_COLUMNS)})"
        )
        conn = self.connect()  # autocommit is off: all rows are committed together
        try:
            cursor = conn.cursor()
            try:
                for row in rows:
                    cursor.execute(sql, _insert_values(row))
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
        except mssql_python.IntegrityError as exc:
            if _is_unique_violation(exc):
                raise LedgerConflict(str(exc)) from exc
            raise
        finally:
            conn.close()
