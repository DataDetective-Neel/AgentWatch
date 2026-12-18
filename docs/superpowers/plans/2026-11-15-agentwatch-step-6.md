# AgentWatch Step 6 implementation plan

> Use the Superpowers test-driven development and verification skills as each slice lands. Keep commits independently reviewable.

**Goal**  Deliver committed governance events and produce explainable, tenant-scoped investigations while the operational gateway continues to authorize actions independently.

**Architecture**  A worker projects committed outbox records into PostgreSQL. Explicit Snowflake mode also delivers the same versioned, allowlisted events to the warehouse. Event-time rules operate over the PostgreSQL projection so investigators can use the same rules during an outage. Findings, incidents, and their audit records are committed together.

**Stack**  FastAPI, SQLAlchemy, PostgreSQL, Alembic, Snowflake SQL API, React and TanStack Query.

## Implementation slices

- [x] Establish the Step 5 baseline and push it to `codex/agentwatch-step-6`.
- [x] Add `CanonicalEvent` and `normalize_event` and persist the PostgreSQL projection in revision `0006`. Test legacy outbox replay, strict tenant joins, and removal of sensitive payload fields.
- [x] Add durable per-target claims in revision `0007`. Exercise concurrent workers, retry and lease expiry, quarantine, replay, and Snowflake outage recovery. Confirm the local watermark and Snowflake acknowledgement advance independently.
- [x] Add the Snowflake SQL API sink and setup SQL. Test the confirmed-acceptance path and remote errors with a test transport.
- [x] Run R1–R6 from `detect_findings` over event-time windows, including late arrivals. Store findings with deterministic IDs and record incident linkage and system-authored audit events in the same transaction.
- [x] Add tenant-authorized risk list, detail, summary and pipeline metrics. Integrate the Risk Intelligence register and evidence timeline in the governance console.
- [x] Add a reproducible synthetic event replay, documented configuration, a data-flow diagram, and the Step 7 handoff. Run Alembic verification, the complete test suites, and a browser flow against PostgreSQL.
- [x] Verify live Snowflake delivery as `AGENTWATCH_SERVICE`. The read-only check passed. A synthetic event and its replay produced one raw row with the expected payload hash.

## Review cases

- Identical timestamps and out-of-order events must produce deterministic results.
- An unacknowledged Snowflake acceptance must be safe to retry with its stable event identity.
- Replaying a finding must preserve reviewer decisions and incident status.
- Missing relationship evidence must leave the event unassociated wherever the operational records cannot establish the link.
- Credentials, arbitrary reason text, and bank or document contents must stay out of the warehouse payload.
