# Step 7 architecture and recovery

See the [deployment guide](hosting.md) for cutover and verification. Payments remain simulated.

```mermaid
flowchart LR
    Agents["Vendor, Invoice and Payment Agents"] -->|Bearer over HTTP| API["FastAPI and gateway"]
    Humans["Human reviewers and investigation console"] -->|Bearer over HTTP| API
    API -->|Tenant-scoped transaction| DB[("PostgreSQL")]
    Pay["Trusted payment worker"] -->|Claim, recheck, simulate| DB
    Risk["Analytics worker"] -->|Lease outbox, project, correlate| DB
    Risk -->|Optional allowlisted event projection| WH[("Snowflake")]
```

## Authorization and integrity

- FastAPI derives the actor, tenant and roles from the bearer token. Agents submit references and intent through the existing HTTP clients. Deploy each independent agent with its own token and API endpoint. Keep database URLs, human tokens and Snowflake credentials in their respective trusted services.
- Financial writes run under the tenant lock. They commit the workflow mutation, audit row and outbox envelope together. Policy administration and incident management have their own authenticated transactional handlers. A gateway exception rolls back protected changes, and eligible denials can still be audited under the caller's tenant.
- The payment gateway binds the source invoice and validation version, vendor, amount, currency, due date, beneficiary account and its version, category and active policy. At each stage it checks the current evidence. Each required role needs a distinct eligible reviewer. Revalidation after a committed claim handles policy, scope or evidence changes while a payment is scheduled.
- The trusted worker records claim and simulation as `payment-worker` and keeps the proposing agent as the workflow subject. Only the worker constructs this internal identity. Prior audit rows retain their original attribution. The simulator records a single operation keyed by payment ID. A timeout closes automated execution and opens reconciliation. An authorized human can observe the recorded outcome.
- The audit row holds actor or system identity, tenant, action, database time, trace, outcome and policy version where applicable. Evidence IDs and references reside in the operation result or validation snapshot. Authentication failures occur before a tenant or actor can be established and produce a trace-only security log. Incident and risk events may have no applicable financial policy.
- Revision `0009` blocks ordinary audit updates, deletes and truncation through a PostgreSQL trigger. Its protection relies on database ownership and privileges. Owners and superusers can disable the trigger, alter the table or restore a modified database. There is no externally anchored hash chain. Separate database ownership and independently retained exports are production controls. [PostgreSQL privileges](https://www.postgresql.org/docs/17/ddl-priv.html)
- The analytics worker reads the outbox after commit. It tracks local and remote delivery independently and projects a validated subset. Correlation uses committed event times and persisted identifiers. Findings and incidents are available through authorized dashboard APIs. Snowflake is a downstream destination with no authority over workflow state.

## Recover interrupted work

| Failure or symptom | Recovery |
| --- | --- |
| API or PostgreSQL interruption | Restore database connectivity and check `/api/v1/health/ready`. For requests with idempotency keys, retry the original payload with its original key. Inspect the recorded entity and trace before attempting a new action. A lost response can follow a successful commit. |
| Payment scheduler stopped or crashed after a claim | Restart the trusted worker with the same database. Scheduled jobs are durable. An already committed claim retains its original operation key. Compare the payment status, execution attempt and audit trace if the job remains open. |
| Unavailable policy or stale evidence | Restore a valid active policy or correct the source evidence through the gateway. An unavailable payment policy leaves due jobs queued and can produce repeated worker hold events. Review any new payment version and schedule again if the controls moved the payment out of its scheduled state. |
| Simulator reports `RECONCILIATION_REQUIRED` | Use the reconciliation endpoint with a permitted human account and a reason. It reads the simulator's recorded status. Leave unknown outcomes open. The scheduler will not issue a new operation. |
| Analytics worker crash or lost acknowledgement | Restart the analytics worker against the same database. Claims become eligible after the lease or retry time. Snowflake may receive the same tenant and event ID again and its `MERGE` preserves one logical accepted row under the configured writer. |
| Warehouse outage | Check the queue age, retry and dead-letter metrics under **Risk Intelligence**. Restore the configured account, role and network path and run `scripts.analytics_worker --check-snowflake`. Local processing and financial authorization are independent of warehouse acceptance. |
| Invalid or exhausted analytics delivery | Review the event ID, trace and safe error code. Resolve the source, deployment or parser issue under an authorized operator workflow, then use `scripts.analytics_worker --requeue EVENT_UUID --tenant TENANT_ID --target local` or `--target snowflake`. Keep original audit rows for investigation. |
| Late arrival | Monitor correlation lag and inspect the resulting incident after projection. The engine reevaluates the bounded event-time window when new inputs arrive and retains stable finding IDs. |

## Migrate and recover the schema

Revision `0008` preserves historical rows and expands the audit identity constraint for the payment worker. Revision `0009` adds the trigger. Apply Alembic head ahead of the new payment worker and coordinate worker restart with the schema upgrade. Back up PostgreSQL before a deployment upgrade and verify restore separately. Once worker-attributed events exist, downgrade across `0008` is rejected to preserve those records. Use a forward fix or an approved restore procedure with a defined recovery point. See the [Step 7 verification results](step-7-security.md) for the local migration exercise.
