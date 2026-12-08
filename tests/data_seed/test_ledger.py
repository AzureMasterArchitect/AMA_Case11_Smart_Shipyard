"""``shipyard_seed.ledger``: the SQL ledger schema and the database user of ``id-commit-api`` (05 §3, 08 §3.11)."""

from __future__ import annotations

import re
import uuid

import pytest
from shipyard_seed import ledger

from tests.infra.support import REPO_ROOT

LEDGER_SQL_FILE = REPO_ROOT / "data" / "sql" / "001_ledger.sql"


def test_sql_sid_literal_is_the_little_endian_client_id() -> None:
    """Covers: DATA-01, SEC-02 (VAL-C01)."""
    assert ledger.sql_sid_literal("01234567-89ab-cdef-0123-456789abcdef") == "0x67452301AB89EFCD0123456789ABCDEF"
    client_id = uuid.uuid4()
    literal = ledger.sql_sid_literal(str(client_id).upper())
    assert re.fullmatch(r"0x[0-9A-F]{32}", literal)
    assert bytes.fromhex(literal[2:]) == client_id.bytes_le
    with pytest.raises(ValueError):
        ledger.sql_sid_literal("not-a-guid")


def test_split_sql_batches_splits_on_go_lines_only() -> None:
    """Covers: DATA-01, DEP-04 (VAL-C06)."""
    script = "\n".join(
        [
            "-- header comment",
            "GO",
            "SELECT 'GO' AS word;",
            "  go  ",
            "GOTO done;",
            "done: SELECT 1;",
            "Go -- trailing comment",
            "-- only a comment",
            "GO",
            "SELECT 2;",
        ]
    )
    assert ledger.split_sql_batches(script) == ["SELECT 'GO' AS word;", "GOTO done;\ndone: SELECT 1;", "SELECT 2;"]
    assert ledger.split_sql_batches("") == []


def _sql_statement_lines(text: str) -> list[str]:
    lines = []
    for line in text.splitlines():
        stripped = " ".join(line.split())
        if stripped and not stripped.startswith("--") and stripped.upper() != "GO":
            lines.append(stripped)
    return lines


def test_ledger_ddl_is_the_data_model_ddl() -> None:
    """Covers: DATA-03, DATA-01, DEP-04 (VAL-C08, VAL-C06)."""
    spec = (REPO_ROOT / "Specification" / "05-data-model-and-mock-data.md").read_text(encoding="utf-8")
    section = spec[spec.index("## 3. Ledger") : spec.index("## 4. Knowledge index")]
    match = re.search(r"```sql\n(?P<ddl>.*?)```", section, re.DOTALL)
    assert match
    script = LEDGER_SQL_FILE.read_text(encoding="utf-8")
    assert _sql_statement_lines(script) == _sql_statement_lines(match.group("ddl"))
    batches = ledger.split_sql_batches(script)
    assert len(batches) == 2
    assert "IF SCHEMA_ID(N'ledger') IS NULL EXEC(N'CREATE SCHEMA ledger');" in batches[0]
    assert "CREATE TABLE" not in batches[0]
    assert "IF OBJECT_ID(N'ledger.ScheduleLedger', N'U') IS NULL" in batches[1]
    assert "LEDGER = ON (APPEND_ONLY = ON)" in batches[1]


def test_commit_api_user_sql_is_parameterised_and_least_privilege() -> None:
    """Covers: SEC-02, DATA-03 (VAL-S01)."""
    sql = ledger.COMMIT_API_USER_SQL
    assert sql.count("?") == 2
    assert "QUOTENAME(@name)" in sql
    assert "TYPE = E" in sql
    grants = re.findall(r"GRANT ([A-Z, ]+) ON (\S+) TO", sql)
    assert grants == [("SELECT, INSERT", "ledger.ScheduleLedger")]
    assert not re.search(r"\b(UPDATE|DELETE|ALTER|CONTROL|db_owner)\b", sql.replace("DROP USER", ""))
    assert "ledger_type_desc" in ledger.LEDGER_STATUS_SQL
    assert ledger.validate_identity_name("id-commit-api-abc123") == "id-commit-api-abc123"
    for name in ("", "id", "x]; DROP TABLE t; --", "id commit", "-leading-dash"):
        with pytest.raises(ledger.SeedError):
            ledger.validate_identity_name(name)
    assert ledger.connection_string("sql-x.database.windows.net", "shipyard-ledger") == (
        "Server=tcp:sql-x.database.windows.net,1433;Database=shipyard-ledger;Encrypt=yes;TrustServerCertificate=no"
    )
