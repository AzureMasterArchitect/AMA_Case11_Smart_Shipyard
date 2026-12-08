"""Azure SQL ledger schema and the database user of ``id-commit-api`` (Specification/05 §3 and §9).

The tower seeding job connects as the server's Microsoft Entra administrator (``id-seed-tower``) through the private
endpoint, runs ``data/sql/001_ledger.sql`` and creates the commit API's user with least privilege.
"""

from __future__ import annotations

import re
import uuid


class SeedError(RuntimeError):
    """A failure with an actionable message; the job logs it and exits non-zero."""


def sql_sid_literal(client_id: str) -> str:
    """SID of an Entra service principal: the client ID as ``CAST(<uniqueidentifier> AS VARBINARY(16))``."""
    return "0x" + uuid.UUID(client_id).bytes_le.hex().upper()


def connection_string(server: str, database: str) -> str:
    return f"Server=tcp:{server},1433;Database={database};Encrypt=yes;TrustServerCertificate=no"


_GO_LINE = re.compile(r"^\s*GO\s*(--.*)?$", re.IGNORECASE)


def _has_statement(lines: list[str]) -> bool:
    return any(line.strip() and not line.strip().startswith("--") for line in lines)


def split_sql_batches(script: str) -> list[str]:
    """Split a T-SQL script on lines that contain only ``GO`` (as sqlcmd does); drop comment-only batches."""
    batches: list[str] = []
    current: list[str] = []
    for line in script.splitlines():
        if _GO_LINE.match(line):
            if _has_statement(current):
                batches.append("\n".join(current).strip())
            current = []
        else:
            current.append(line)
    if _has_statement(current):
        batches.append("\n".join(current).strip())
    return batches


# Parameters: identity name, SID literal ("0x" + 32 hex digits). The SID is validated by CONVERT and QUOTENAME
# quotes the name, so the dynamic SQL cannot be injected. A user with a stale SID (identity re-created) is replaced.
COMMIT_API_USER_SQL = """
SET NOCOUNT ON;
DECLARE @name sysname = ?;
DECLARE @sid varbinary(85) = CONVERT(varbinary(85), ?, 1);
DECLARE @current varbinary(85) = (SELECT sid FROM sys.database_principals WHERE name = @name);
DECLARE @action nvarchar(16) = N'unchanged';
DECLARE @statement nvarchar(max);
IF @current IS NOT NULL AND @current <> @sid
BEGIN
    SET @statement = N'DROP USER ' + QUOTENAME(@name);
    EXEC (@statement);
    SET @current = NULL;
    SET @action = N'recreated';
END;
IF @current IS NULL
BEGIN
    SET @statement = N'CREATE USER ' + QUOTENAME(@name) + N' WITH SID = ' + CONVERT(nvarchar(200), @sid, 1)
        + N', TYPE = E';
    EXEC (@statement);
    IF @action = N'unchanged' SET @action = N'created';
END;
SET @statement = N'GRANT SELECT, INSERT ON ledger.ScheduleLedger TO ' + QUOTENAME(@name);
EXEC (@statement);
SELECT @action;
""".strip()

LEDGER_STATUS_SQL = """
SELECT t.ledger_type_desc, (SELECT COUNT_BIG(*) FROM ledger.ScheduleLedger)
FROM sys.tables AS t
WHERE t.object_id = OBJECT_ID(N'ledger.ScheduleLedger');
""".strip()

_IDENTITY_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{2,127}$")


def validate_identity_name(name: str) -> str:
    if not _IDENTITY_NAME.fullmatch(name or ""):
        raise SeedError(f"COMMIT_API_IDENTITY_NAME {name!r} is not a managed identity name")
    return name
