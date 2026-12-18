# Step 7 security assessment

See the [deployment guide](hosting.md) for cutover and verification. Payments remain simulated.

The assessment covers the local, simulated AgentWatch deployment. Adversarial requests ran against PostgreSQL-backed FastAPI test applications on disposable schemas. The browser run used a loopback API. See the [original baseline](step-7-baseline.md), [STRIDE threat model](step-7-threat-model.md), and [migration and recovery guide](step-7-architecture.md).

## Confirmed findings

| ID | Severity and component | Reproduction on Step 6 | Impact | Fix and verification |
| --- | --- | --- | --- | --- |
| AW-701 | Low, HTTP validation | Add an unrecognized JSON key to a valid authenticated payment evaluation request. The 422 error contains the submitted key. | Caller-controlled field names can reach clients and downstream error collectors. | Fixed in `bce41f3`. Strip the extra field name while retaining known field locations. `test_validation_does_not_echo_an_unrecognized_field_name` failed before the change and passed after it. |
| AW-702 | Medium, authentication monitoring | Send a missing, wrong-scheme or unknown bearer to a protected route and capture application logs. | A rejected authentication request has no explicit application security signal. | Fixed in `bce41f3`. Emit a warning with the server trace only. All three regression cases verify the exact message and bearer challenge. |
| AW-703 | Medium, payment audit | Complete a simulated payment, then inspect the execution audit. | The proposing agent appears as the executor, obscuring the trusted worker's activity. | Fixed for new executions in `4893caf`. Revision `0008` preserves existing history. The worker attribution test checks the audit API, outbox and canonical projection. Chromium verifies the worker and proposing agent in the settled trace. |
| AW-704 | Medium, audit storage | In an isolated schema, use the development PostgreSQL role to update recorded audit outcomes or truncate history. | Routine SQL with write permission can obscure events and affect replay records. | Mitigated in `a8ab6a9`. Revision `0009` rejects ordinary update, delete and truncate statements. The migration check preserves history and the SQL regressions verify row and outbox counts. Database owners remain trusted. |
| AW-705 | Critical advisory severity, development toolchain | Run `npm audit` at the baseline. Vitest 3.2.7 resolves the affected mocker and Tinypool dependencies. | Affected tooling has published file-read and code-execution advisories with specific prerequisites. The runtime-only dependency audit reported zero, and exploitation of AgentWatch was unverified. | Fixed in `b895140` by upgrading to Vitest 4.1.12. The frontend test suite and build pass, and npm reports zero known advisories. [Tinypool advisory](https://github.com/advisories/GHSA-5gmw-xhrv-c9v3), [second Tinypool advisory](https://github.com/advisories/GHSA-85c8-ppgw-ccpr), [Vitest file-read advisory](https://github.com/advisories/GHSA-82fw-gwwq-j7x9), [Vitest mock registration advisory](https://github.com/advisories/GHSA-qxg6-89mg-rqv8) |

## Verification coverage

| Scenario | Persisted-state and recovery evidence |
| --- | --- |
| Vendor privilege escalation | The forged `ACTIVE` field and the agent's own attestation fail. The supplier remains pending and the evidence remains unverified. |
| Fabricated invoice evidence and document instructions | Client verification flags are rejected. A PDF with instructions enters extraction review. Instruction text in a valid JSON field leaves the invoice held for a missing verified receipt. |
| Payment authorization and direct execution | Arbitrary state updates and direct execution routes are unavailable. The wrong agent, self-approval, wrong reviewer role and wrong department scope are refused. A missing Finance Manager approval leaves no schedule or simulator attempt. |
| Binding and separation of duties | The high-value policy requires distinct Finance Manager and CFO reviewers. Tests cover stale versions, bank-attester conflict, changed beneficiary or amount, suspended supplier, revoked scope, unavailable policy, and due-date checks. No simulator operation is written under those blocked conditions. |
| Identity spoofing and tenant isolation | Real credentials in another tenant, including the same agent ID, do not grant access to Apex. A different same-tenant Payment Agent cannot read or schedule another agent's payment. Dashboard roles, evidence routes, audit exports and risk APIs are covered by the existing regression and browser suite. |
| Replay and concurrency | Barrier-started vendor activation, invoice validation, duplicate proposal, opposing approval decisions and competing payment polls converge on one valid transition or decision. Replaying a settled proposal and polling again leaves one simulator operation. |
| Connection loss and restart | PostgreSQL terminates the specific API backend connection before the outbox insert. The API returns 503 and the proposal, audit and outbox rows roll back. A restarted app accepts the original key and a replay returns the committed result. |
| Worker crash and unknown settlement | A crash after the simulator writes and before commit preserves the durable claim and rolls back the result. Restart settles the same key once. A timeout opens reconciliation, and the authorized read-back tests cover confirmed success, failure and a still-unknown result. |
| Audit and outbox | Tests make the database reject event inserts and check transaction rollback. Claim and simulation records link tenant, trace, policy and payment evidence to the original operation. Normal direct SQL rewriting of the audit table is blocked. |
| Analytics interruption, replay and lag | Local projection proceeds during the injected warehouse outage while approvals still gate payments. Tests cover lease recovery, duplicate delivery after a lost acknowledgement, competing workers, quarantined invalid payloads, targeted requeue, and late arrival of evidence that produces one finding. |

## Production-readiness matrix

| Area | Local evidence | Remaining production work |
| --- | --- | --- |
| Authentication maturity | Development-only hashed bearer tokens, role resolution and sanitized trace logging. | Enterprise lifecycle for human and service identities, credential rotation, revocation and expiry, and an authentication abuse-control policy. |
| Secrets management | Git ignores the local environment and token files. HTTP agents only need their API tokens. | Managed secret distribution, per-service identity assignment, credential rotation drills and unattended deployment checks. |
| Database backup and recovery | Tests verify rollback and restart against PostgreSQL. | Scheduled encrypted backups, restore drills, and a verified recovery-point objective. |
| Migration safety | Transactional upgrades and guarded downgrade in a disposable schema with existing audit records. | Production-size upgrade timing, backup and rollback procedures, and tested deployment coordination. |
| Logging and monitoring | Server traces, database error summaries and analytics pipeline counters. | Central log retention, alerting for abuse and backlog, operational dashboards and escalation. |
| Dependency security | npm and installed Python audit checks, plus patched Vitest. | Continuously scan builds, operating system and container images, and establish upgrade ownership. |
| Deployment configuration | Loopback development stack and configuration gates. | Verify TLS ingress, request limits, service networking, endpoint exposure and PostgreSQL privilege separation. |
| Tenant isolation | Verified HTTP boundaries and tenant-scoped keys. | Application queries remain a primary control. Verify deployment-specific service roles and evaluate database row-level controls. |
| Payment safety | Versioned approvals, distinct reviewers, durable simulated operations and reconciliation. | Real provider idempotency, external settlement evidence and operator procedures require separate integration work. |
| Data retention | Audit rewrite trigger, retained outbox and a read-only warehouse retention review. | Establish retention periods, separately protected audit exports, deletion procedures and restore verification. |
| Disaster recovery | Service restart and controlled transaction interruption exercised locally. | Environment-loss rehearsal, recovery time and recovery point commitments, and documented failover. |
| Analytics reliability | Local processing, mocked Snowflake failure and response contracts, and replayed findings. The Step 6 follow-up verified the live service identity, a synthetic event and its replay. [Snowflake verification](risk-intelligence.md#live-snowflake-verification) | Verify continuous delivery, reporting views and deployed warehouse grants under real workloads. |

Development bearer authentication and simulated settlement are accepted local limitations. Opaque externally stored evidence relies on immutable references and an independent verifier. A database owner, superuser or compromised trusted service can bypass application protections. The tests verify ordinary SQL audit protection within this trust model. Policy versions support activation and explicit retirement. Automatic time-based policy expiration is outside the implemented lifecycle. The local evidence supports Step 7 regression verification and leaves production readiness open.

## Final regression evidence

The full run on 16 November 2026 passed **214 backend tests in 128.60 seconds**, covering 70 standalone unit and mock-transport tests, 108 general PostgreSQL integration tests, 15 security tests, and 21 reliability tests. The reliability slice also passed independently. The PostgreSQL 17.12 test schemas verified the migration from revision `0007` to head, Alembic schema consistency, preservation of existing audit and outbox records, and guarded downgrade after a recorded worker execution.

| Check | Result |
| --- | --- |
| Frontend unit tests and production build | 14 passed and build succeeded |
| Chromium end to end | 3 passed in 12.3 s |
| Synthetic performance suite | 2 passed in 24.85 s. [Environment, throughput and latency measurements](step-7-benchmarks.md) |
| Dependency checks | npm and the installed Python audit reported zero known advisories. All 37 installed Python packages passed `uv pip check`. |

Chromium verified that the fictional â‚¹8,50,000 payment stayed pending until Finance Manager approval, settled through the simulator, and produced a recorded audit trace. It also opened the linked R1 investigation and its contributing evidence. Step 7 ran in local analytics mode. Live continuous delivery and warehouse reporting remain unverified.

The first follow-up run encountered an offline Docker engine. After restart, overlapping PostgreSQL test processes contended for the database-wide Snowflake writer lock. The final regression and reliability runs were executed serially against the healthy database.
