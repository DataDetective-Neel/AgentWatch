# Invoice governance

```mermaid
flowchart LR
    Source[Invoice JSON or PDF] --> Agent[Invoice Agent over HTTP]
    Agent --> Gateway[AgentWatch Gateway]
    Admin[Procurement admin and receipt verifier] --> Gateway
    Reviewer[Invoice reviewer] --> Gateway
    Gateway --> Policy[Versioned invoice policy]
    Policy --> Checks[Vendor evidence, PO, receipts, duplicates, and terms]
    Checks --> Transaction[PostgreSQL state, audit, and outbox]
    Transaction --> Handoff[Current validation API]
```

The independent [Invoice Agent](../agents/invoice.py) imports the API schemas and uses HTTP with its own bearer token. It can submit JSON, upload an original PDF, request validation, read its own invoices, and submit corrections. The same gateway handles vendor, invoice, and trusted procurement writes. Roles are assigned to human identities by the server. A receipt verifier must be different from the user who recorded the receipt.

## Transaction and storage

At each authorized write, the gateway locks the tenant row, checks idempotency, loads the active policy, and runs the operation. Invoice state, review cases, validation history, audit events, and outbox events commit atomically. The lock serializes invoice writes with vendor suspension, policy activation, receipt verification, and other validations in the tenant. Idempotency is scoped to tenant, caller, and action. Historic replay returns the original response and trace. Reuse of a key for a different request returns `409`. A missing or invalid active invoice policy returns `503` and is retriable after configuration is corrected.

Alembic revision `0003` adds tenant-scoped POs, PO lines, receipts, receipt lines, invoices, invoice lines, validation records, review cases, and original PDF evidence. Compound keys constrain tenant relationships. Receipt lines also reference a line on the receipt's PO. Money uses integer currency minor units and quantities use `NUMERIC(15,4)`. Original PDFs are stored by invoice and SHA-256 digest in PostgreSQL, including replaced uploads. Reviewer downloads return attachments. Structured evidence can refer to an external immutable document ID, and the server supplies a JSON content reference when one is absent.

## Lifecycle and review

1. Intake writes the `RECEIVED` transition and persists either `EXTRACTED` or `HOLD` with an extraction-review case. The gateway result records the transitions even when they occur in one transaction.
2. The agent requests validation. The workflow transitions through `PENDING_VALIDATION` and saves a new immutable result with the exact active invoice policy, vendor verification version, evidence references, duplicate candidates, failure codes, and the inputs used. Failed controls yield `HOLD` or `DISPUTED`. Confirmed duplicates yield terminal `REJECTED`.
3. A reviewer can request a correction, dispute the invoice, reject it, or authorize another validation attempt. A request for correction requires a new invoice revision. A manual dispute must be resolved by a reviewer. Retry authorization can clear the review requirement for the observed policy, invoice revision, vendor evidence, PO and receipts, and duplicate candidates. Every retry runs the financial checks again.
4. A correction re-enters intake and increments the invoice revision. An associated vendor stays bound to the record. A previous success becomes stale in the same transaction. The earlier validation records remain available. A `VALIDATED` invoice can also be explicitly re-evaluated with a fresh request key.

Each status response includes `validation_current`. It checks the invoice revision, current invoice and vendor policies, `ACTIVE` vendor state, evidence age, review and verification controls, and the trust inputs used for the latest successful attempt. The `validated` endpoint coordinates this read with the tenant's write lock and returns `409` if the validation is stale. A historic `VALIDATED` record continues to reserve its duplicate identity and PO capacity while it remains the stored state. A correction or a fresh unsuccessful validation releases that reservation.

## Matching and policy

- The vendor must be tenant-local, `ACTIVE`, and match the supplied legal name or registered alias and GSTIN when submitted. Current identity and registration attestations are mandatory. Bank verification is required by either the invoice policy or the active vendor policy. The invoice policy limits evidence age. Unresolved vendor review holds the invoice.
- The PO must belong to that vendor, be authorized, use the invoice currency, and contain all claimed line references. It supplies the authoritative category, line prices, tax, quantity and amount ceilings, and payment term in calendar days. Dates are evaluated in UTC. The engine checks both rounding consistency and prior validated claims using exact arithmetic. A receipt must identify its PO lines, have authenticated verification, and carry its own evidence reference. Duplicate receipt numbers and reuse of the same evidence reference on a PO are blocked.
- The seeded configuration uses zero rounding and variance allowances. A policy administrator can set absolute unit-price, tax, and rounding tolerances in minor units, verified receipt overdelivery tolerance in units, and due-date variance in days. Receipt overdelivery tolerance can accommodate measured receipts. The cumulative invoice caps still apply to ordered quantities, accepted quantities, and authorized and supported amounts. Categories explicitly listed in `two_way_categories` use PO limits without a receipt prerequisite.
- Duplicate screening always checks the normalized vendor and invoice-number pair, source bytes or canonical JSON fingerprint, and vendor, PO, date, and amount. The possible duplicate date window is configurable. A matching number for an unrelated supplier is allowed. Strong matches against an eligible earlier submission or a validated record block acceptance. PostgreSQL also enforces unique validated vendor-number pairs and validated fingerprints. Possible matches and the policy's optional universal reviewer gate can be cleared only for the inspected validation context.

## Text PDF intake

Send the file as raw `application/pdf` to `POST /invoices/pdf` or `PUT /invoices/{invoice_id}/correction/pdf` using the configured tenant prefix. The first parser supports labelled INR invoices with calendar dates, rupee amounts with up to two decimal places, and one `Item` row per PO line. Other currencies go through structured JSON in policy-approved integer minor units. `GSTIN` can be omitted.

```text
Invoice Number: AW-1042
Supplier: Sundial Precision
GSTIN: 27AAAAA1234A1Z5
PO Number: PO-120
Invoice Date: 2026-11-10
Due Date: 2026-12-10
Currency: INR
Subtotal: 1000.00
Tax: 180.00
Total: 1180.00
Item: 1 | Pump housing | 1 | 1000.00 | 180.00 | 1180.00
```

Item fields are PO line number, description, quantity, unit price, line tax, and line total. The extractor returns field page numbers and a confidence label based on whether all required fields matched the supported layout. Financial validation uses independently stored purchase and receipt data. Scanned, encrypted, ambiguous, malformed, and unsupported layouts go to extraction review. The initial resource limits are 5 MiB per upload and 20 pages. The `extract_pdf` boundary returns a common `ExtractionResult` for future extractor implementations. See the [pypdf text extraction documentation](https://pypdf.readthedocs.io/en/latest/user/extract-text.html).

## Step 4 handoff

The [payment governance workflow](payment-governance.md) implements the protected payment checks and worker.

Use `GET /api/v1/tenants/{tenant_id}/invoices/{invoice_id}/validated` with a tenant Payment Agent credential to discover whether a specific invoice has a current successful validation. A `200` returns the invoice and validation record. Bind any future payment workflow to the tenant, invoice ID, revision, validation ID, amount, currency, PO, vendor, vendor verification version, and policy version. Treat `409` as a hold and `403` or `404` as inaccessible evidence.

The `INVOICE_VALIDATE` outbox event reports invoice status, validation ID and version, policy and vendor verification version, evidence, trace, and failure codes. `INVOICE_CORRECT` and `INVOICE_CORRECT_PDF` report a new intake state. A future consumer can use events as a trigger to query the current validation. At a future protected payment operation, recheck this evidence under the same transaction lock before making a payment decision, and apply the independent payment policy and idempotency controls there. The handoff API returns evidence for that decision. It has read-only access.

This development deployment trusts the PostgreSQL connection, bearer-token role provisioning, and authenticated human attestations. Production identity, malware isolation for uploads, external evidence retention, and outbox publishing are deployment work.
