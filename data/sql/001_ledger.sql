-- Smart Shipyard (Case 11): schedule ledger of the Commit API (Specification/05-data-model-and-mock-data.md §3).
-- Executed by the tower seeding job (src/data_seed, Specification/08-infrastructure.md §3.11) on every deploy of the
-- data-seed service; every batch is idempotent.
-- Batches are separated by lines that contain only GO (split by the job, not sent to the server).
-- The append-only ledger table rejects UPDATE, DELETE and TRUNCATE by design (VAL-C08).

IF SCHEMA_ID(N'ledger') IS NULL EXEC(N'CREATE SCHEMA ledger');
GO

IF OBJECT_ID(N'ledger.ScheduleLedger', N'U') IS NULL
BEGIN
  CREATE TABLE ledger.ScheduleLedger (
    EntryId        BIGINT IDENTITY(1,1) NOT NULL,
    RunId          NVARCHAR(80)  NOT NULL,
    EntryType      NVARCHAR(16)  NOT NULL,
    HullId         NVARCHAR(16)  NOT NULL,
    ChangeOrderId  NVARCHAR(16)  NOT NULL,
    ProposalId     NVARCHAR(80)  NOT NULL,
    OptionId       NVARCHAR(16)  NULL,
    ActorType      NVARCHAR(16)  NOT NULL,
    ActorId        NVARCHAR(64)  NOT NULL,
    ActorName      NVARCHAR(256) NOT NULL,
    PayloadHash    CHAR(64)      NOT NULL,
    Payload        NVARCHAR(MAX) NOT NULL,
    TraceId        NVARCHAR(64)  NULL,
    CreatedAtUtc   DATETIME2(3)  NOT NULL CONSTRAINT DF_ScheduleLedger_CreatedAtUtc DEFAULT SYSUTCDATETIME(),
    CONSTRAINT PK_ScheduleLedger PRIMARY KEY (EntryId),
    CONSTRAINT UQ_ScheduleLedger_Run_Entry UNIQUE (RunId, EntryType),
    CONSTRAINT CK_ScheduleLedger_EntryType CHECK (EntryType IN (N'PROPOSAL', N'APPROVAL', N'REJECTION', N'COMMIT')),
    CONSTRAINT CK_ScheduleLedger_ActorType CHECK (ActorType IN (N'agent', N'user', N'service'))
  ) WITH (LEDGER = ON (APPEND_ONLY = ON));
END
GO
