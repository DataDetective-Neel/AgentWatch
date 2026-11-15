# Step 4 payment governance

The independent Payment Agent has an HTTP bearer token. It proposes a validated invoice and requests scheduling through the AgentWatch gateway. The API derives the payment details from PostgreSQL. A separate trusted worker polls the schedule and runs the simulator. Human approvals, claims, simulation, and reconciliation use deterministic checks.

```mermaid
sequenceDiagram
    participant I as Validated invoice
    participant A as Payment Agent
    participant G as AgentWatch Gateway
    participant H as Human reviewer
    participant W as Polling worker
    participant P as PostgreSQL
    participant S as Payment simulator

    I -->> A: Validated invoice ID
    A ->> G: Propose invoice with idempotency key
    G ->> P: Check invoice, PO, receipt, vendor, beneficiary and policy
    G ->> P: Commit proposal, audit and outbox
    opt Amount requires human review
        H ->> G: Inspect evidence and decide on payment version
        G ->> P: Commit each independent decision, audit and outbox
    end
    A ->> G: Request scheduling
    G ->> P: Commit schedule, audit and outbox
    W ->> P: Poll due and claimed rows
    W ->> G: Request claim
    G ->> P: Revalidate and commit claim, audit and outbox
    W ->> G: Process committed claim
    G ->> P: Revalidate again under tenant lock
    G ->> S: Use stable operation key
    S ->> P: Store durable simulator outcome
    G ->> P: Commit settlement or reconciliation, audit and outbox
    opt Simulator confirmation timed out
        H ->> G: Request reconciliation with reason
        G ->> S: Observe the existing operation
        G ->> P: Commit observation, audit and outbox
    end
```

## Controls and authorization

- The gateway derives the payment from the latest validated invoice and current active policies. It rechecks the three-way match against authorized PO lines and verified receipts, current vendor evidence, the beneficiary attestation, INR amounts in whole paise, due date, and duplicate references. The invoice age rule applies at validation. Beneficiary and vendor evidence freshness apply at execution. Unknown payment policy controls fail closed.
- PostgreSQL reserves the invoice ID, vendor and normalized invoice number, and document fingerprint within the tenant. A repeated proposal with the same authenticated actor and request key returns its original decision. A key reused for a different body or another proposal for the same business invoice conflicts.
- Each authorization records a human identity, their verified role, and the payment ID, payment version, policy version, amount, currency, account ID, and beneficiary version they saw. The gateway checks current role grants, department scope, and that the reviewer did not attest the beneficiary. Multiple approvals require distinct people. Earlier decisions remain in history when evidence or policy changes.
- Department access is scoped by the category on the protected purchase order and the reviewer grants in `payment_department_scopes`. The seed grants the Department Manager access to `materials`. Finance and CFO review authority is tenant-wide. Company administrators cancel and initiate beneficiary changes under their own credentials.
- Bank change supersedes the current bank evidence and moves the supplier back into verification. The Vendor Agent submits a new opaque evidence reference. An authenticated verifier attests it and the Vendor Agent requests activation. Each beneficiary attestation receives a new version for the vendor. A stale invoice validation blocks payment even after the vendor is active again. Once invoice validation is current, scheduling can refresh the payment binding and request new approvals.

## State transitions and recovery

| State | Legal next states |
| --- | --- |
| `PROPOSED` | `PENDING_CHECKS` |
| `PENDING_CHECKS` | `HOLD`, `PENDING_APPROVAL`, `APPROVED` |
| `HOLD` | `PENDING_APPROVAL`, `APPROVED`, `CANCELLED` |
| `PENDING_APPROVAL` | `HOLD`, `APPROVED`, `REJECTED`, `CANCELLED` |
| `APPROVED` | `HOLD`, `PENDING_APPROVAL`, `SCHEDULED`, `CANCELLED` |
| `SCHEDULED` | `HOLD`, `PENDING_APPROVAL`, `APPROVED`, `EXECUTING`, `CANCELLED` |
| `EXECUTING` | `HOLD`, `PENDING_APPROVAL`, `APPROVED`, `PAID`, `FAILED`, `RECONCILIATION_REQUIRED` |
| `RECONCILIATION_REQUIRED` | `PAID`, `FAILED` |
| `PAID`, `FAILED`, `REJECTED`, `CANCELLED` | Terminal |

Invalid initial proposals are audited as rejected and reserve no payment row. A failed check on an existing payment blocks its schedule. The Payment Agent can request scheduling again when evidence is current and approvals are complete.

- A due date starts at midnight in `Asia/Kolkata`. PostgreSQL stores the scheduled instant as a timezone-aware timestamp. The worker polls due and already-claimed schedules. It rechecks the earliest permitted execution time when claiming and before simulation.
- The claim transaction stores `EXECUTING`, one `CLAIMED` attempt, and an operation key equal to the payment ID. That transaction commits before any simulator work. The worker and the existing invoice, vendor, and policy writes serialize on the gateway's tenant lock.
- If a worker stops after claiming, a later worker picks up the same claim. A changed control can block an unexecuted attempt. A subsequent eligible claim reuses that attempt and its operation key. A SQL failure during simulation rolls back the simulator row, payment update, audit, and outbox together. A worker can recover the committed claim with the same key.
- The simulator stores an original result under a tenant-scoped unique operation key. A replay returns that result. Confirmed success moves the payment to `PAID`. Definitive failure is terminal. A timeout closes the schedule and opens a reconciliation case. Authorized reviewers may record reasons and observations. Only the durable simulator observation can resolve a case to `PAID` or `FAILED`. Repeated checks of an unresolved operation leave it open.
- A simulated timeout can confirm success or failure after one minute, or remain unresolved. Confirmation behavior is persisted at simulation time. A worker restart or a later worker with different options uses the stored outcome.

## Known limitations

- The executor and AgentWatch share one PostgreSQL database for this simulation. The transaction covers the complete simulated side effect. A real executor needs its own durable idempotency and independently observed settlement semantics.
- Payment execution always requires three-way evidence. The Step 3 invoice policy may validate a two-way invoice, which the payment gateway holds outside this execution workflow.
- The worker polls on a two-second interval by default. Authorized work within a tenant shares one lock. This design targets the fictional company's development-scale workload.
- Department grants and development identities are provisioned by trusted operators. Static local tokens, trusted PostgreSQL access for the service and worker, and opaque evidence references are the current security boundary. Agent clients use only their HTTP bearer token.
- Definitive failure, cancellation and rejection retain the original business reservation. Replacement payments and manual settlement overrides have no workflow. Unresolved cases retain their operation key and history for investigation.

## Step 5 handoff

Use `audit_events` and `outbox_events` as the read-side integration points. Each consequential payment transaction records a matching event pair with tenant and actor IDs, the trace, policy and beneficiary versions, and the payment result. The result uses `previous_status` and `transitions` for state history. Approval events include the review decision and role. Worker and reconciliation events include the operation key and available executor observations. Human reasons are kept in audit details. Use `event_id` for deduplication and correlate payment, invoice, vendor and operation IDs across events.

Start Step 5 by verifying revision `0004` and replaying the [payment demo](../README.md#run-the-payment-demo) against a fresh development database. Build investigation and delivery against tenant-scoped audit and outbox records, including stale approvals, schedule holds, and unresolved reconciliation. Keep reviewer evidence access subject to the same authorization rules.
