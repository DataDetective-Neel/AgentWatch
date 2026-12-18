# Step 6 risk intelligence

## Data flow

```mermaid
flowchart LR
  A[Vendor, invoice and payment agents] --> B[Existing FastAPI gateway]
  B --> C[PostgreSQL business state, audit and outbox]
  C --> W[Independent analytics worker]
  W --> P[Versioned PostgreSQL event projection]
  P --> R[Event-time correlation and R1 to R6]
  R --> F[PostgreSQL findings and linked incidents]
  F --> C
  F --> D[Risk Intelligence console]
  W -->|Snowflake mode| S[Snowflake raw events]
  S --> N[Normalized events, findings and views]
```

The worker reads committed events only. Local projection and rule evaluation use the same normalized contract the worker sends to Snowflake. Both modes keep the gateway on PostgreSQL. The warehouse is used for historical analytics and reporting. Risk investigation stays available locally during warehouse outages.

## Delivery and event versioning

- Canonical version `1` uses the original audit UUID and UTC event time. Warehouse delivery adds receipt time and a SHA-256 hash of the canonical JSON. Opaque vendor, invoice, payment, review and evidence IDs are included as available. The worker excludes banking references, documents, access tokens, raw input and arbitrary human notes.
- Per-target PostgreSQL state tracks claims, attempts, errors and acknowledgements. Expired claim leases can be recovered after a restart. Snowflake uses an idempotent `MERGE` keyed by tenant and event ID. A writer lock serializes concurrent workers against the same PostgreSQL database. At-least-once delivery can resend a previously accepted event while preserving one logical warehouse row. [Snowflake SQL API reference](https://docs.snowflake.com/en/developer-guide/sql-api/reference)
- Local mode accepts into PostgreSQL only. The original `outbox_events.published_at` records confirmed Snowflake acceptance. The worker retains local results if Snowflake is unreachable. Retry and dead-letter metrics are visible through `/api/v1/tenants/{tenant_id}/risk/pipeline`.
- Rules use committed event times and stable IDs to recalculate windows around late arrivals. The findings endpoint uses the associated incident’s live status and assignee. Reprocessing an existing finding preserves the original decision and evidence snapshot. An active incident for the same business subject may be reused. A system audit event records each new finding.

## Rule defaults

| Rule | Trigger and window |
|---|---|
| R1 | A payment proposal within 72 hours of a recorded beneficiary change for that vendor. |
| R2 | Invoice receipt and payment proposal within seven days of a vendor’s first activation. |
| R3 | Three distinct invoices held or disputed for the same vendor in 30 days. |
| R4 | Two proposals or repeated execution attempts for the same invoice or operation within 24 hours. |
| R5 | An 80% share of approvals for the same role within 14 days, with at least five approvals, another observed reviewer, four distinct invoices and two distinct vendors in the dominant reviewer’s approvals. |
| R6 | An invoice or payment event within 30 days of an unresolved vendor identity concern. |

Risk scores rank investigations from 0–100. The detail view shows the weighted components, event evidence, financial exposure where known, and rule-specific review guidance. The relationship joins use persisted IDs from the gateway and verified operational links. A shared address can raise an identity concern. Confirming vendor identity requires separate evidence.

Base points for R1 through R6 are 55, 45, 40, 45, 45, and 55 respectively. A sequence inside one quarter of its window earns 10 points, and one inside half the window earns 5. Repetition adds 4 per extra occurrence up to 12. Each additional agent kind adds 5, and available evidence references add 5 once. INR exposure adds 6 at ₹50,000 or 12 at ₹5,00,000. Default thresholds for medium, high, and critical severity are 45, 65, and 85.

Set `ANALYTICS_RISK_R1_WINDOW` through `ANALYTICS_RISK_R6_WINDOW` to ISO 8601 durations such as `P3D` or `PT24H` to change the event windows. Threshold variables use the `ANALYTICS_RISK_` prefix with `R3_MIN_INVOICES`, `R4_MIN_ATTEMPTS`, `R5_MIN_APPROVALS`, `R5_MIN_INVOICES`, `R5_MIN_VENDORS`, `R5_MIN_PERCENT`, `MEDIUM_THRESHOLD`, `HIGH_THRESHOLD`, and `CRITICAL_THRESHOLD`. Use the same window and threshold settings across workers. A persisted rule version and findings retain the original evidence and score.

## Permissions and operations

- The console uses the existing incident reader roles for cross-agent findings. Every query includes the authenticated tenant. Generated findings have an explicit `risk-engine` actor in audit history. Incident changes still use the existing editor permissions and state transitions.
- Snowflake’s service role writes analytics history. Give warehouse readers only their tenant-scoped secure views. Keep service credentials in an untracked local environment or the deployment’s secret store. SQL requests use TLS and server-side parameter binding.
- Check the latest Snowflake delivery result, queue age, retry counts and dead-letter counts before assuming warehouse data is current. After fixing a delivery configuration failure, retry dead-lettered events using the worker’s targeted `--requeue` command. Keep PostgreSQL evidence and incident history according to the approved retention schedule. Coordinate any warehouse cleanup with queued replay so purged event IDs cannot be reintroduced before their source records expire.

```powershell
.venv\Scripts\python.exe -m scripts.analytics_worker --requeue EVENT_UUID --tenant TENANT_ID --target snowflake
```

Run warehouse quality and retention review against one explicit tenant using `004_data_quality.sql` and `005_retention_review.sql`. The retention review defaults to a 365-day cutoff and is read-only. Cleanup follows an operator-approved schedule. The raw table’s one-day Time Travel setting supports recovery.

## Live Snowflake verification

**17 December 2026 recheck:** the configured read-only worker check failed with `SNOWFLAKE_HTTP_401_390422`. Current access is blocked. This response does not establish whether the earlier `390432` network-policy blocker is fixed. No live event delivery was performed. Follow the [current recovery steps](completion-review.md#current-external-blockers-and-exact-follow-up).

The earlier November handoff recorded a read-only check as `AGENTWATCH_SERVICE` with `AGENTWATCH_INGEST_ROLE`, synthetic acceptance and replay, and exactly one row with the expected hash in `RAW_AGENT_EVENTS`. Historical evidence does not establish current access or continuous delivery.

## Known limitations and Step 7 handoff

- Reporting views and continuous delivery remain unverified in the live account. The Snowflake sink’s local tests use the SQL API response contract. [Snowflake programmatic access token requirements](https://docs.snowflake.com/en/user-guide/programmatic-access-tokens)
- The synthetic tenant demonstrates rule behavior using 30 days of reproducible events. Fictional procurement IDs there are for correlation only. The authenticated payment demo produces records with navigable vendor, invoice and payment pages. The findings are investigation priorities. Detection performance on production records remains unmeasured.
- Tenant windows are reevaluated from retained events instead of keeping distributed streaming state. Measure those queries before considering incremental window storage or tuning Snowflake clustering.
- For Step 7, use the canonical event ID and deterministic finding ID as integration keys. Build alert routing and acknowledgements on the existing outbox. Keep operational permissions and payment authorization independent of any new detection or analytics consumers.
