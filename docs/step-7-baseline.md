# Step 7 baseline

Measured on 15 November 2026 at Step 6 commit `d53929d`, before Step 7 changes. The local checkout and tracked branch were clean. The PostgreSQL integration and Playwright runs used disposable schemas.

| Check | Result |
| --- | --- |
| `python -m pytest -q` | 193 passed in 136.61 s |
| `npm test` | 14 passed |
| `npm run build` | Passed |
| `python -m scripts.test_console` | 3 passed in Chromium in 12.2 s |
| `python -m alembic -c backend/alembic.ini check` | No new upgrade operations detected |
| `uv pip check` and `pip-audit` against the installed Python versions | Compatible dependencies and zero known vulnerabilities reported |
| `npm audit` and `npm audit --omit=dev` | 3 affected dependency entries in the full scan (2 critical, 1 moderate), zero in the runtime-only scan |

Windows with Python 3.14.10, PostgreSQL 17.12 in Docker, Node 26.7.0, and npm 11.19.0. The dependency scanner counts package entries and associated advisories can overlap.

| Boundary | Existing behavior reviewed | Gap at baseline |
| --- | --- | --- |
| Authentication | Development-only static bearers, hashed at rest. The server resolves tenant, actor and human roles. Agent SDKs call HTTP. | No credential expiry or rotation service, and no dedicated authentication failure log. |
| Gateway | Financial HTTP writes check tenant and action-specific permissions. The tenant lock serializes mutations and replay. Policy and incident writes use separate authorized, audited transactions. | Direct PostgreSQL access is trusted. No database row-level security or deployed service-role isolation is demonstrated. |
| Vendor | An owning Vendor Agent submits opaque references. Human verifiers attest, reviewers clear duplicates, and activation rechecks current evidence and policy. | External evidence immutability and verifier processes require operational controls. |
| Invoice | Validation uses stored vendor, purchase order and receipt rows. Strict request schemas reject client-supplied verification fields. The PDF extractor recognizes a fixed set of labels. | No adversarial test feeds instructions in a PDF and verifies persisted invoice state. Validation error locations can contain submitted field names. |
| Payment | Proposal and business-invoice uniqueness, separate approvers, versioned binding, due-date checks, revalidation at claim and execution, and a durable simulator operation and reconciliation status. | Payment claim and simulation audit records attribute the actor to the proposing agent although the trusted worker made the decision. No paired approval-decision race test. |
| Audit and outbox | State, audit insertion and outbox insertion share a commit. Existing PostgreSQL failure tests force outbox inserts to fail and verify rollback. | Audit rows can be updated by privileged SQL. Database owner access and external retention remain trust boundaries. |
| Analytics | Durable local and optional Snowflake delivery, projection and correlation. Unit and PostgreSQL integration tests cover retry, deduplication, lost acknowledgement, and quarantined events. | The baseline run used local analytics. A separate Step 6 follow-up recorded a live sink check and one-row replay verification. Continuous delivery and reporting grants remained open. |
| End-to-end and performance | The browser fixture already generates a settled payment, real approvals, an incident and a cross-agent finding with audit links. | No consolidated Step 7 demo command, security assessment, readiness matrix or measured benchmark. |

## Implementation sequence

1. Patch the audited frontend tooling while preserving the supported Node range.
2. Reproduce and correct authentication and validation disclosure gaps. Exercise adversarial gateway requests with persisted-state assertions.
3. Test and harden payment worker attribution and audit integrity. Add synchronized PostgreSQL races and interruption coverage to the existing suite.
4. Extend the existing demo rather than duplicating intake, approval, execution, and analytics logic. Measure the requested performance paths on isolated synthetic data.
5. Publish the threat model, security verification and findings, recovery steps and production-readiness assessment. Rerun the complete regression to record actual evidence.
