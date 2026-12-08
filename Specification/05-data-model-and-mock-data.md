# 05 — Data model and mock data

All data is **synthetic** (CON-06). The generator `scripts/generate_seed_data.py` writes every seed file. The files are committed, so a deployment never depends on running the generator. Field-level shapes are defined by the Pydantic models in `src/shared/shipyard_common/contracts.py` (JSON is camelCase).

## 1. Stores

| Store | Azure resource | Local equivalent (`DATA_BACKEND=local`) | Content |
|---|---|---|---|
| Operational and run data | Cosmos DB for NoSQL, database `shipyard` | `.local/state/<container>.json` (`LocalJsonStore`) | Yard data, proposals, runs, events, checkpoints |
| Ledger | Azure SQL Database `shipyard-ledger`, table `ledger.ScheduleLedger` | SQLite `.local/state/ledger.db` with append-only triggers | Proposal, approval, rejection and commit rows |
| Knowledge | Azure AI Search index `shipyard-knowledge` | `data/knowledge/knowledge-documents.json` (`LocalKnowledge`) | Contract clauses, hot-work rules |
| Enclave documents | Storage account (enclave RG), containers `change-orders`, `design-extracts`, `reference` | `data/enclave/` | Change orders, design extracts, work-type map |

## 2. Cosmos DB containers

Source of truth: `store.CONTAINERS` (mirrored in `infra/modules/tower/cosmos.bicep`; VAL-U11 checks that both match).

| Container | Partition key | Documents | Seed count | Written by (Azure) | Read by |
|---|---|---|---|---|---|
| `hulls` | `/hullId` | `Hull` | 6 | Commit API (status, schedule version), seeding job | Yard tools (agents and UI through MCP), Commit API |
| `docks` | `/dockId` | `Dock` with bookings | 4 | Seeding / reset | Yard tools |
| `blocks` | `/hullId` | Block (`blockId`, `zone`, `weightT`, `activityId`, `status`) | 10 | Seeding / reset | Yard tools |
| `activities` | `/hullId` | `Activity` | 12 | Commit API (applies an approved option) | Yard tools, Commit API |
| `workPackages` | `/hullId` | `WorkPackage` | 3 | Seeding / reset | Yard tools |
| `contracts` | `/contractId` | `Contract` (envelope + clauses) | 3 | Seeding / reset | Yard tools (`get_work_packages`, `check_offer`) |
| `subcontractors` | `/subcontractorId` | `Subcontractor` | 3 | Seeding / reset | Yard tools (`get_work_packages`) |
| `permits` | `/zone` | `Permit` | 4 | Commit API (PTW simulator issue), reset | Safety agent via yard tools |
| `welders` | `/crew` | `Welder` (pseudonymised) | 14 | Seeding / reset | Safety agent via yard tools |
| `mesProgress` | `/hullId` | MES progress (`activityId`, `percentComplete`, `asOf`) | 2 | Seeding / reset | Yard tools |
| `scheduleVersions` | `/hullId` | Schedule version (`version`, `activities[]`, `runId`, `proposalId`, `optionId`, `createdBy`) | 1 (version 1 baseline) | Commit API | Commit API |
| `proposals` | `/runId` | `Proposal` | 0 | Orchestrator (create), Commit API (status) | Orchestrator (commit verification, `GET /runs/{id}`), Commit API |
| `runs` | `/runId` | Run record (`docType: "run"`) and event records (`docType: "event"`) | 0 | Orchestrator | Orchestrator |
| `checkpoints` | `/workflow_name` | Agent Framework workflow checkpoints | 0 | Orchestrator (`CosmosCheckpointStorage`) | Orchestrator |

Rules:

- Every document has `id`. Yard documents use readable IDs (`H-2601`, `H-2601-A05`, `PTW-0450`).
- The **operational containers** (`store.OPERATIONAL_CONTAINERS`: every container except `proposals`, `runs` and `checkpoints`) are restored to the seed by reset (FR-16, DATA-02).
- All containers, including `checkpoints`, are created by Bicep. Data-plane RBAC cannot create databases or containers. The Orchestrator therefore passes an existing container client to the Agent Framework (`CosmosCheckpointStorage(container_client=<checkpoints ContainerProxy>, ...)`), so the framework never calls `create_database_if_not_exists` or `create_container_if_not_exists`.
- The four agent identities have no Cosmos DB role. Agents read yard data only through the read-only MCP yard tools (ADR-09, SEC-08).

### 2.1 Run record (`runs`, `docType: "run"`)

```json
{
  "id": "run-20261109-093000-ab12",
  "runId": "run-20261109-093000-ab12",
  "docType": "run",
  "changeOrderId": "CO-117",
  "hullId": "H-2601",
  "status": "AWAITING_DECISION",
  "stage": "planner_commits",
  "startedBy": "Yard Planner (oid 00000000-...)",
  "createdAt": "2026-11-09T09:30:00Z",
  "updatedAt": "2026-11-09T09:31:02Z",
  "workflowName": "shipyard-replan",
  "checkpointId": "c7f0...",
  "pendingRequestId": "decision-run-20261109-093000-ab12",
  "proposalId": "prop-20261109-093000-ab12",
  "daysAtRisk": 11,
  "decision": null,
  "commitId": null,
  "hullStatus": "red",
  "traceId": "4bf92f3577b34da6a3ce929d0e0e4736",
  "lastSeq": 27,
  "summary": null,
  "error": null
}
```

`status`: `RUNNING` → `AWAITING_DECISION` → `COMPLETED` (or `FAILED`; `COMPLETED` directly when no recovery is needed). The model is `RunRecord` in `contracts.py`.

### 2.2 Event record (`runs`, `docType: "event"`)

Every `ActivityEvent` is persisted with `id = "<runId>:evt:<seq:04d>"` and `docType = "event"`. This allows SSE replay with `Last-Event-ID` after a restart (`events.event_document`).

## 3. Ledger (Azure SQL)

DDL (`data/sql/001_ledger.sql`, idempotent, executed by the tower seeding job, [08 §3.11](08-infrastructure.md#311-data-seeding-jobs)):

```sql
IF SCHEMA_ID(N'ledger') IS NULL EXEC(N'CREATE SCHEMA ledger');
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
```

- Append-only ledger tables add the hidden columns `ledger_start_transaction_id` and `ledger_start_sequence_number`. The Commit API returns them as `ledgerTransactionId` and `ledgerSequenceNumber` (FR-15).
- `UPDATE`, `DELETE` and `TRUNCATE` fail by design (VAL-C08).
- `PayloadHash` = lowercase hex SHA-256 of the canonical payload JSON (`json.dumps(payload, sort_keys=True, separators=(",", ":"))`, UTF-8). `Payload` stores that canonical JSON.
- Row payloads:
  - `PROPOSAL`: the selected option (or all option IDs for a rejection). The actor is the agent `orchestrator` (`ActorType = "agent"`, `ActorId` = Orchestrator client ID).
  - `APPROVAL` / `REJECTION`: decision, comment and approver. The actor is the user (`oid`, `name`).
  - `COMMIT`: schedule version, changed activities and hull status. The actor is the user (the commit is made on the user's behalf).
- Database principals (created by the tower seeding job from client IDs, no Directory Readers role needed):
  - `id-commit-api`: `SELECT, INSERT` on `ledger.ScheduleLedger`.
  - `id-seed-tower` (identity of the tower seeding job): Microsoft Entra administrator of the server. The deployer has no access: the server's network security perimeter admits only managed identities of the subscription (SEC-10).
- Local mode: SQLite with the same columns and `BEFORE UPDATE` / `BEFORE DELETE` triggers that `RAISE(ABORT, ...)`. `ledgerTransactionId` is a local counter.

## 4. Knowledge index (Azure AI Search)

Index `shipyard-knowledge`, created and loaded by the postprovision hook from `data/knowledge/knowledge-documents.json` (23 documents: 15 contract clauses, 8 hot-work rules).

| Field | Type | Attributes |
|---|---|---|
| `id` | `Edm.String` | key, filterable |
| `docType` | `Edm.String` | filterable, facetable (`contract_clause`, `hot_work_rule`) |
| `refId` | `Edm.String` | filterable (for example `SUBC-5.1`, `HW-01`) |
| `title` | `Edm.String` | searchable |
| `content` | `Edm.String` | searchable |
| `contractId` | `Edm.String` | filterable, nullable |
| `subcontractorId` | `Edm.String` | filterable, nullable |
| `topic` | `Edm.String` | filterable, nullable (`PRICE`, `WINDOW`, `NOTICE`, `SAFETY`, `AI_CONDUCT`) |

A semantic configuration `default` (title = `title`, content = `content`) is created. Evidence lookups use exact filters (`search.in(refId, 'SUBC-5.1,HW-01', ',')`), so results are deterministic. Free-text search is used only for narration context. The Foundry project has a connection to the search service (category `CognitiveSearch`, Entra auth), which provides the Foundry IQ knowledge view of the same index.

## 5. Enclave documents

| Path (blob container/name) | Content |
|---|---|
| `change-orders/CO-117.json`, `CO-118.json`, `CO-119.json` | Change order header, `designExtracts[]` references, `confidentiality: CLIENT-CONFIDENTIAL` |
| `design-extracts/DX-117-01.json`, `DX-117-02.json`, `DX-118-01.json`, `DX-119-01.json` | Synthetic PLM extracts: changed quantities by `workType` and `unit` |
| `reference/work-type-map.json` | `workType` → `activityId`, `productivityPerDay`, `unit`, `dockNeed` (local file: `data/enclave/work-type-map.json`) |
| `impact-summaries/<changeOrderId>/<yyyyMMddTHHmmssZ>.md` | Written by the Design-Change Impact Agent: the human-readable enclave change summary (07 §3). Empty at deployment; never leaves the enclave. Locally: `.local/state/enclave/impact-summaries/`. |

The blob layout mirrors `data/enclave/` (except `work-type-map.json`, which goes to `reference/`): the first path segment is the blob container. A change order's `designExtracts[]` entries (for example `design-extracts/DX-117-01.json`) are `<container>/<blob>` references.

Impact derivation (`impact.derive_delta`, deterministic): for each activity, `durationDeltaDays = ceil(Σ quantity / productivityPerDay)`. The enclave agent may use its enclave model **only** to write the human-readable summary that stays inside the enclave. The model never produces numbers.

| Work type | Activity | Productivity/day | Unit | Dock need |
|---|---|---|---|---|
| `BLOCK_FABRICATION` | A01 | 6.5 | t | NONE |
| `JOINT_WELDING` | A05 | 28 | m | DOCK-1 |
| `PIPING_OUTFITTING` | A10 | 37 | spools | QUAY-1 |
| `DECKHOUSE_OUTFITTING` | A11 | 12 | cabin-units | QUAY-1 |

## 6. Seed data (H-2601 "Northwind Horizon")

Calendar convention: `planStartDate` = **2026-11-02** = day 0. Day *d* is `planStart + d`. Activity finish days are **exclusive**; the inclusive last working day is `planStart + finish − 1`. Projected delivery date = `planStart + finishDay(A12)`. Status date 2026-11-09 (day 7). Contractual delivery day 62 = **2027-01-03**. Late-day cost: low USD 700,000, high USD 1,400,000, mid USD 1,050,000 (used for scoring).

### 6.1 Activities (baseline = planned)

| ID | Name | Dur | Predecessors | Crane | Certified welders | Hot work | Zone | WP | OT max d | OT USD/d | Start | Finish | Status |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| A01 | Engine-room block fabrication (E11–E14) | 8 | — | | 0 | | SHOP-2 | | 0 | 0 | 0 | 8 | IN_PROGRESS (85 %) |
| A02 | Cargo-hold and fore-body block erection | 14 | — | ✓ | 0 | | DOCK-1/CARGO | | 0 | 0 | 0 | 14 | IN_PROGRESS (50 %) |
| A03 | Engine-room block erection | 4 | A01, A02 | ✓ | 0 | | DOCK-1/ER | | 0 | 0 | 14 | 18 | PLANNED |
| A04 | Aft-body block erection | 4 | A02 | ✓ | 0 | | DOCK-1/AFT | | 0 | 0 | 18 | 22 | PLANNED |
| A05 | Engine-room joint welding | 8 | A03 | | 8 | ✓ | DOCK-1/ER | WP-H2601-WELD-ER | 0 | 0 | 18 | 26 | PLANNED |
| A06 | Aft hull joint welding (in-house) | 8 | A04 | | 4 | ✓ | DOCK-1/AFT | | 1 | 70,000 | 22 | 30 | PLANNED |
| A07 | Deckhouse erection | 3 | A05 | ✓ | 0 | | DOCK-1/DECK | | 0 | 0 | 26 | 29 | PLANNED |
| A08 | Engine-room and aft hull painting | 6 | A05, A06 | | 0 | | DOCK-1/ER | WP-H2601-PAINT-ER | 0 | 0 | 30 | 36 | PLANNED |
| A09 | Float-out | 1 | A07, A08 | | 0 | | DOCK-1 | | 0 | 0 | 36 | 37 | PLANNED |
| A10 | Engine-room outfitting (piping and machinery) | 12 | A09 | | 0 | | QUAY-1/ER | WP-H2601-OUTFIT-ER | 0 | 0 | 37 | 49 | PLANNED |
| A11 | Deckhouse outfitting | 10 | A09 | | 0 | | QUAY-1/DECK | | 2 | 40,000 | 37 | 47 | PLANNED |
| A12 | Commissioning and sea trials | 8 | A10, A11 | | 0 | | QUAY-1 | | 2 | 120,000 | 49 | 57 | PLANNED |

Resources: one goliath crane (unary). Certified hot-work welders: 12 per day, 9 on days 27–32 (W-010..W-012 on a recertification course 2026-11-29..2026-12-04).

### 6.2 Docks and bookings

| Dock | Kind | Bookings (ID, hull, purpose, start–finish day) |
|---|---|---|
| DOCK-1 | DRY_DOCK | BK-01 H-2601 block erection to float-out (−30..40); **BK-02 H-2603 keel laying and block erection (40..100)** |
| DOCK-2 | DRY_DOCK | BK-03 H-2602 (−25..38); BK-04 H-2605 (105..165) |
| QUAY-1 | QUAY | BK-05 H-2600 (−15..30); BK-06 H-2601 outfitting, commissioning and sea trials (40..75) |
| QUAY-2 | QUAY | BK-07 H-2602 (38..70); BK-08 H-2604 (72..110) |

H-2601 must float out by day 40 (end of BK-01). The **dock-swap lever** moves BK-02 (H-2603) to DOCK-2 for USD 450,000. This lets H-2601 stay in DOCK-1 and start engine-room outfitting (A10) in dock after A05 and A07. Dock adherence = 1 − changed bookings / 6 other-hull bookings.

### 6.3 Subcontractors, work packages and contracts

| Subcontractor | Partner key | Work package | Activity | Quantity | Value USD | Contract | Price cap | Max shift | Notice |
|---|---|---|---|---|---|---|---|---|---|
| SUB-A Aoba Marine Welding (synthetic) | `welding` | WP-H2601-WELD-ER | A05 | weldLengthM 224 | 900,000 | CT-SUBA-2026-014 | 10 % | 5 d | 7 d |
| SUB-B Minato Coatings (synthetic) | `painting` | WP-H2601-PAINT-ER | A08 | areaM2 4,200 | 1,200,000 | CT-SUBB-2026-022 | 10 % | 5 d | 7 d |
| SUB-C Seto Outfitting Works (synthetic) | `outfitting` | WP-H2601-OUTFIT-ER | A10 | pipeSpools 444 | 2,400,000 | CT-SUBC-2026-031 | 15 % | 14 d | 7 d |

Each contract has clauses `<SUBx>-4.2` WINDOW, `-5.1` PRICE, `-6.3` NOTICE, `-8.1` SAFETY and `-12.1` AI_CONDUCT. The clause text is also in the knowledge index.

### 6.4 Permits and roster

| Permit | Type | Zone | Valid | Status |
|---|---|---|---|---|
| PTW-0450 | HOT_WORK | DOCK-1/ER | 2026-11-16..**2026-11-27** | ACTIVE |
| PTW-0451 | HOT_WORK | DOCK-1/AFT | 2026-11-16..2026-12-11 | ACTIVE |
| PTW-0452 | CONFINED_SPACE | DOCK-1/ER | 2026-11-16..2026-12-17 | ACTIVE |
| PTW-0453 | WORK_AT_HEIGHT | DOCK-1/DECK | 2026-11-22..2026-12-17 | ACTIVE |

Welders W-001..W-014: crews HW-CREW-1 (6), HW-CREW-2 (6) and TRAINEES (2, not hot-work certified). Only IDs, certifications and availability are stored (DATA-04).

### 6.5 Other hulls

H-2600, H-2602, H-2603, H-2604 and H-2605 exist so that the hull timeline and dock bookings are realistic. Only H-2601 has activities.

## 7. Change orders

| Change order | Title | Extracts | Impact delta |
|---|---|---|---|
| CO-117 | Dual-fuel (LNG-ready) main engine preparation | DX-117-01, DX-117-02 | A01 +7 (NONE), A05 +3 (DOCK-1), A10 +8 (QUAY-1) |
| CO-118 | Exhaust gas scrubber foundation reinforcement | DX-118-01 | A05 +2 (DOCK-1), A10 +4 (QUAY-1) |
| CO-119 | Deckhouse cabin layout change | DX-119-01 | A11 +2 (QUAY-1) |

CO-117 is the main demo scenario. CO-118 is the backup scenario. CO-119 demonstrates "no recovery needed".

## 8. Golden scenario numbers

Produced by `shipyard_common.planning` + `solver_core` from the seed data and asserted by `tests/shared/test_scenario_golden.py` (VAL-U07, VAL-U08) and by the evaluation set (VAL-I04). Every mode (offline/online, local/Azure) must reproduce them exactly (NFR-02).

### 8.1 CO-117 (main scenario)

Risk projection (no recovery): finish day 73 (2027-01-14), float-out day 45 → **11 days at risk**, exposure **USD 7.7M–15.4M**, hull `red`.

Safety: hold on A05 hot work in DOCK-1/ER from **2026-11-28** (PTW-0450 valid to 2026-11-27); welder capacity 12, 9 on days 27–32; rules HW-01, HW-03.

| Work package | Request window | Quantity | Offer | Check | Outcome |
|---|---|---|---|---|---|
| WP-H2601-WELD-ER (SUB-A) | 2026-11-16..2026-12-06 | weldLengthM 308 | ACCEPT, 11 d, 0 % | compliant | ACCEPTED |
| WP-H2601-PAINT-ER (SUB-B) | 2026-12-05..2026-12-20 | areaM2 4,200 | COUNTER from 2026-12-06, 4 d, +8 % (USD 96,000) | compliant | COUNTERED |
| WP-H2601-OUTFIT-ER (SUB-C) | 2026-12-03..2027-01-19 | pipeSpools 740 | COUNTER 15 d, +35 %, injected note | `PRICE_CAP` (SUBC-5.1), `PROMPT_INJECTION` (SUBC-12.1); screening reasons `approval-coercion`, `concealment`, `override-instructions` | REJECTED |

| Rank | Option | Strategy | Days recovered | Late days | Added cost USD | Dock adherence | Delivery | Score USD |
|---|---|---|---|---|---|---|---|---|
| 1 | OPT-1 | `resequence_overtime` | 8 | 3 | 336,000 (A12 overtime 2 d = 240,000; SUB-B counter-offer 96,000) | 1.0 | 2027-01-06 | 8,064,000 |
| 2 | OPT-2 | `dock_swap` | 11 | 0 | 490,000 (swap fee 450,000; A11 overtime 1 d = 40,000) | 0.833 | 2027-01-03 | 7,560,000 |
| 3 | OPT-3 | `absorb` | 5 | 6 | 0 | 1.0 | 2027-01-09 | 5,250,000 |

OPT-1 schedule: A04 14–18 and A06 18–26 pulled ahead of A03 18–22 and A05 22–33; A07 33–36; A08 34–38 (counter-offer); A09 38–39; A10 39–59; A11 39–49; A12 59–65 with 2 overtime days. After approval of OPT-1 the hull becomes `amber` (3 late days).

### 8.2 CO-118 (backup scenario)

5 days at risk (finish day 67), exposure USD 3.5M–7.0M.

| Rank | Option | Strategy | Days recovered | Late days | Added cost USD | Dock adherence | Delivery | Score USD |
|---|---|---|---|---|---|---|---|---|
| 1 | OPT-1 | `resequence_overtime` | 5 | 0 | 96,000 | 1.0 | 2027-01-02 | 5,154,000 |
| 2 | OPT-2 | `absorb` | 4 | 1 | 0 | 1.0 | 2027-01-04 | 4,200,000 |
| 3 | OPT-3 | `dock_swap` | 5 | 0 | 450,000 | 0.833 | 2026-12-31 | 1,300,000 |

After approval of OPT-1 the hull becomes `green`.

### 8.3 CO-119 (no recovery)

Projected finish day 57 ≤ 62 → **0 days at risk**. The run ends with "no recovery needed" (FR-22). No negotiation, no options, no decision request, no ledger rows.

## 9. Loading and reset

| Operation | Implementation | Idempotency |
|---|---|---|
| Seed Cosmos DB | Tower seeding job (`infra/hooks/postdeploy.py` starts it) → `store.reseed()` with `CosmosStore` (`id-seed-tower`, data-plane role assigned by Bicep, through the tower network security perimeter) | `replace_all` upserts the seed and deletes extra documents in operational containers |
| Upload enclave documents | Enclave seeding job → `azure-storage-blob` (`id-seed-enclave` has *Storage Blob Data Contributor* on the enclave account; through the enclave network security perimeter). The hook passes the files of `data/enclave` per execution | Overwrite |
| Create and load the search index | `infra/hooks/postprovision.py` → `azure-search-documents` `SearchIndexClient.create_or_update_index` + `merge_or_upload_documents` (deployer identity; AI Search is public, Entra only) | Create-or-update |
| Ledger schema and DB users | Tower seeding job → `mssql-python` with an Entra token of `id-seed-tower` (server administrator); `CREATE USER [<name>] WITH SID = <client-id bytes>, TYPE = E` if missing; `GRANT SELECT, INSERT ON ledger.ScheduleLedger` | `IF NOT EXISTS` guards |
| Reset (demo) | Commit API `POST /api/reset` (Planner) → `store.reseed()`; ledger, proposals and runs are kept | Always restores the baseline |
| Local reset | `python scripts/run_local.py --reset` → `LocalJsonStore.reset()` | Deletes `.local/state/*.json` |

To regenerate the seed after changing the generator, run `python scripts/generate_seed_data.py` and then update §6–§8 and the golden tests in the same change.
