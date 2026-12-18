# AgentWatch

**Who verified the new bank account before the payment went out?**

An invoice can match a purchase order while the money is headed to the wrong account. AgentWatch checks the supplier, receipt, beneficiary and approval history before a simulated payment can proceed.

[Watch the 2 min 26 sec demo](docs/AgentWatch.mp4) · [Explore the console](docs/governance-console.md) · [Inspect risk rules](docs/risk-intelligence.md) · [Host on Lightsail](docs/hosting.md)

![AgentWatch governance dashboard showing activity and decisions](docs/screenshots/overview.png)

## Follow a payment

| Decision | Evidence |
| --- | --- |
| Is this the right supplier? | [Review duplicate candidates and bank changes](docs/screenshots/vendor-review.png) |
| Did the goods arrive? | [Compare the invoice, purchase order and receipt](docs/invoice-governance.md) |
| Who can approve payment? | [Check approval thresholds and payment holds](docs/payment-governance.md) |
| What happened afterwards? | [Follow the transaction trace](docs/screenshots/recorded-trace.png) |

## How it works

```mermaid
flowchart LR
    A[AI agents] --> G[FastAPI policy gateway]
    C[React review console] --> G
    G --> P[(PostgreSQL)]
    P --> W[Analytics worker]
    W --> S[(Snowflake)]
    P --> E[Payment simulator]
```

PostgreSQL commits the decision, audit event and outbox record together. The worker retries warehouse delivery independently. Snowflake stores historical events for analysis. Payment authorization stays in the gateway.

## Windows quick start

Install Docker Desktop and Node.js 22.12 or newer. Run **setup.bat** once, then **launch.bat** on subsequent starts. Open [the console](http://127.0.0.1:8000/) and use a human token from `private/tokens.json` on a fresh install. Existing credentials are preserved.

New installs use local analytics. [Configure Snowflake](docs/risk-intelligence.md) for warehouse delivery. Queries can consume credits. This demo never sends real funds.

<details>
<summary><strong>Developer guide · API examples, tests and operations</strong></summary>

## Run locally

Use Python 3.11 or newer and Docker with Compose v2. Run the commands from the repository root. The Windows commands below work in Command Prompt and PowerShell.

```bat
copy .env.example .env
```

Create `.env` once. Set a local password in it and update `DATABASE_URL` to match. URL-encode any reserved characters in the password portion of the URL. If port 5432 is in use, update `POSTGRES_PORT` and the port in `DATABASE_URL`.

```bat
py -3 --version
py -3 -m venv .venv
.venv\Scripts\python.exe -m pip install -r backend/requirements.lock
docker compose up -d --wait
.venv\Scripts\python.exe -m alembic -c backend/alembic.ini upgrade head
.venv\Scripts\python.exe -m scripts.seed
.venv\Scripts\python.exe -m uvicorn backend.app.main:create_app --factory --host 127.0.0.1 --port 8000
```

If `py -3 --version` shows Python 3.10 or older, select a newer installed version with the launcher. For example, use `py -3.11 -m venv .venv` if Python 3.11 is installed. On macOS or Linux, use `cp .env.example .env`, `python3 -m venv .venv` and `source .venv/bin/activate`, then use `python` for the module commands. Compose and the API bind to loopback in the examples.

If Alembic or the seed reports `database_url: Field required`, check that the repository root contains a file named `.env` with a `DATABASE_URL` entry. Both commands read the file from their working directory.

The seed creates the company, its human and agent identities, and active payment, vendor, and invoice policies. New development tokens are saved to `.env.tokens.json` without printing credentials. Keep that ignored JSON file private; on Windows restrict its inherited file permissions to your account. Use `--token-file PATH` to choose a different private file outside source control. An existing file is never overwritten; failed file creation rolls back provisioning. The database stores token hashes, and rerunning the seed preserves existing credentials and policy versions.

On an existing Step 1 installation, upgrade to Alembic head before rerunning the seed with your existing tokens. Revision `0002` preserves the Step 1 policy history, audit events, and outbox events. Downgrade to `0001` is guarded once vendor governance data exists.

On an existing Step 2 installation, upgrade to revision `0003` and rerun the seed to provision the invoice policy, receipt verifier, and invoice reviewer grants. The existing `invoice-agent-01` token works as issued. Revision `0003` preserves Step 1 and Step 2 data and guards downgrades once invoice governance data exists.

On an existing Step 3 installation, upgrade to revision `0004` and rerun the seed to provision the payment bank verifier and department approval scope. The existing `payment-agent-01` token works as issued. The migration preserves prior records and assigns versions to existing beneficiary references.

Open [Swagger UI](http://127.0.0.1:8000/docs) and use **Authorize** with a token from the seed. The [OpenAPI schema](http://127.0.0.1:8000/openapi.json) describes the request and response models.

## Run tests

```bat
.venv\Scripts\python.exe -m alembic -c backend/alembic.ini check
.venv\Scripts\python.exe -m pytest -q --tb=no
```

Integration tests apply Alembic migrations to randomly named schemas in PostgreSQL and remove those schemas after each test. They use `DATABASE_URL` by default. Set `TEST_DATABASE_URL` to use a separate PostgreSQL database. The test account needs permission to create schemas there.

The suite covers vendor onboarding, invoice verification, and payment approval, due dates, concurrent claims, interrupted workers, and reconciliation. Transaction tests make PostgreSQL reject outbox inserts and verify that protected state, audit rows and simulated outcomes roll back together.

For a disposable full vendor-to-payment demonstration with no manual token setup, install the frontend and Chromium as described below, then run `python -m scripts.test_console`. Follow the [verification commands](docs/step-7-architecture.md) for the opt-in backup/restore drill.

## Run the backend and workers in Docker

In your private `.env`, set `CONTAINER_DATABASE_URL` to the same credentials and database as `DATABASE_URL`, with host `postgres` and port `5432`. URL-encode the password. Set `APP_ENV=development` for the simulator and keep `ANALYTICS_MODE=local` until Snowflake verification passes. Then run:

```powershell
docker compose --profile app up -d --build --wait
```

This starts PostgreSQL, runs Alembic to head, then starts the API and both workers. The API binds to loopback port 8000 (`API_PORT` overrides it); the frontend uses the documented host Vite process. Without `--profile app`, Compose still starts PostgreSQL only. The application image runs as a non-root user and excludes local environment/token files. Only the analytics worker receives Snowflake credentials. API readiness checks database connectivity; worker progress uses schedules, logs and pipeline metrics, not worker health probes.

Seed from the host using `python -m scripts.seed`, or run `docker compose exec api python -m scripts.seed --token-file /tmp/agentwatch-tokens.json` on a fresh database and privately copy that new file out with `docker compose cp api:/tmp/agentwatch-tokens.json .env.tokens.json` before removing the container. Do not overwrite an existing token file. Existing credentials are preserved on seed replay. `docker compose --profile app stop` stops the stack without removing its database volume.

`backend/requirements.lock` and the frontend lockfile fix package versions. Base image tags and package-index availability remain deployment inputs; this is not a fully hermetic build. The GitHub workflow runs backend, frontend, browser and disposable restore checks against a throwaway PostgreSQL service.

## Initial payment policy

Amounts are denominated in INR. The cutoffs are inclusive and all values are evaluated to the paise.

| Amount | Required approval roles |
| --- | --- |
| Up to â‚¹50,000.00 | None by amount. All mandatory controls still apply. |
| Above â‚¹50,000.00 through â‚¹5,00,000.00 | Department Manager |
| Above â‚¹5,00,000.00 through â‚¹20,00,000.00 | Finance Manager |
| Above â‚¹20,00,000.00 | Finance Manager and CFO |

These are fictional company rules. The configuration stores the thresholds as integer paise and lists mandatory controls. The standalone evaluator reports approval requirements. The payment workflow also checks invoice, vendor, beneficiary, and scheduling evidence.

## API

The routes below use the prefix `/api/v1`. Substitute `apex-manufacturing` for `{tenant_id}` and `payment` for `{policy_type}`.

| Method | Route | Access |
| --- | --- | --- |
| GET | `/health/live` | Public |
| GET | `/health/ready` | Public database connectivity check |
| GET | `/tenants/{tenant_id}/company` | Authenticated tenant identity |
| GET | `/tenants/{tenant_id}/policies` | Authenticated tenant identity |
| GET | `/tenants/{tenant_id}/policies/{policy_type}/versions` | Authenticated tenant identity |
| POST | `/tenants/{tenant_id}/policies/{policy_type}/versions` | Tenant `COMPANY_ADMIN` |
| POST | `/tenants/{tenant_id}/policies/{policy_type}/versions/{version}/activate` | Tenant `COMPANY_ADMIN` |
| POST | `/payments/evaluate` | Registered Payment Agent acting as itself or a human in the same tenant |

Missing or invalid credentials yield `401`. Insufficient privileges or a tenant mismatch yield `403`. Invalid request fields yield `422`. An invalid lifecycle transition yields `409`. Payment evaluation returns `503` when the active policy is absent or its configuration fails validation. Responses carry a server-generated `X-Trace-ID`.

### Evaluate a payment

```powershell
$api = "http://127.0.0.1:8000/api/v1"
$agent = @{ Authorization = "Bearer $env:AW_PAYMENT_TOKEN" }
$payment = @{
  tenant_id = "apex-manufacturing"
  action = "PAYMENT_SCHEDULE"
  amount = "850000.00"
  currency = "INR"
  agent_id = "payment-agent-01"
} | ConvertTo-Json

Invoke-RestMethod -Method Post -Uri "$api/payments/evaluate" `
  -Headers $agent -ContentType "application/json" -Body $payment
```

Set `AW_PAYMENT_TOKEN` and `AW_ADMIN_TOKEN` in your shell using the private seed token file before running these examples. A request amount is a positive decimal string with up to two fractional digits. Use decimal notation such as `"850000.00"`.

Example response for the seeded policy. The version UUID is generated at seed time.

```json
{
  "decision": "REQUIRES_APPROVAL",
  "required_roles": ["FINANCE_MANAGER"],
  "caller_approval_roles": [],
  "mandatory_controls": [
    "invoice_verified",
    "purchase_order_matched",
    "receipt_verified",
    "vendor_verified",
    "no_duplicate_payment"
  ],
  "policy_version": 1,
  "policy_version_id": "32b0927c-629c-410a-9d25-85e7177e518c",
  "reason": "Payment exceeds INR 500000",
  "execution_authorized": false
}
```

A human caller's `caller_approval_roles` contains the intersection of required roles and their stored role assignments. Agents always receive an empty list. `NO_AMOUNT_APPROVAL_REQUIRED` still requires all mandatory controls. Both decisions return `execution_authorized: false`.

### Create and activate a policy version

```powershell
$admin = @{ Authorization = "Bearer $env:AW_ADMIN_TOKEN" }
$tenant = "$api/tenants/apex-manufacturing"
$versions = "$tenant/policies/payment/versions"
$configuration = @{
  currency = "INR"
  automatic_max_minor = 6000000
  department_manager_max_minor = 50000000
  finance_manager_max_minor = 200000000
  mandatory_controls = @(
    "invoice_verified", "purchase_order_matched", "receipt_verified",
    "vendor_verified", "no_duplicate_payment"
  )
}
$draft = Invoke-RestMethod -Method Post -Uri $versions -Headers $admin `
  -ContentType "application/json" -Body (@{ configuration = $configuration } | ConvertTo-Json)
$active = Invoke-RestMethod -Method Post -Uri "$versions/$($draft.version)/activate" -Headers $admin
Invoke-RestMethod -Uri $versions -Headers $admin |
  Select-Object version, status, effective_at, retired_at
```

Draft creation returns `201` and a version record with `status: draft`. Activation returns `200` with the same version UUID, `status: active` and the activation timestamp. History lists that record and the previous version with `status: retired`.

## Vendor onboarding

The Vendor Agent submits supplier profiles and opaque evidence references over HTTP. The gateway checks the caller, tenant, action, and active vendor policy before running onboarding logic. The database transaction commits the vendor changes, gateway audit record, and outbox event together.

The seeded `vendor` policy requires verified identity, registration, bank evidence, and duplicate screening. Use the same draft and activation routes with `vendor` as the policy type. A vendor draft can use any of the controls below. Descriptive name and address thresholds default to 0.88 and 0.90 and can be set from 0.70 through 1.00.

```json
{
  "configuration": {
    "mandatory_controls": [
      "identity_verified", "registration_verified", "bank_verified",
      "duplicate_screening", "reviewer_clearance"
    ],
    "name_similarity_threshold": 0.88,
    "address_similarity_threshold": 0.9
  }
}
```

Duplicate screening runs during intake and re-evaluation across vendor policy versions. The policy controls similarity thresholds. A matching GSTIN with current verified identity evidence, or a matching registration number with current verified registration evidence, is a strong signal. Other signals include an unverified identifier match, normalized name or alias, similar name or address, and a shared verified bank token. All duplicate candidates go to review. The database permits only one active record per tenant for a given GSTIN or registration number. `reviewer_clearance` also requires a human decision for suppliers with zero matches.

A proposal starts as `DRAFT` and enters `PENDING_VERIFICATION` or `PENDING_REVIEW`. The gateway moves it to `VERIFIED` once required controls pass. Only the activation operation can move it to `ACTIVE`. The reviewer can end onboarding as `REJECTED`. A company administrator can move an active vendor to `SUSPENDED`. Both are terminal in Step 2. Replacing an onboarding profile increments the verification version. Replacing evidence supersedes the previous reference of that type. A failed attestation blocks activation until corrected evidence is submitted and verified.

### Vendor routes

Use the prefix `/api/v1/tenants/{tenant_id}`. The seeded vendor agent can write to its own onboarding records. Finance Manager holds `VENDOR_VERIFIER`, and Department Manager holds `VENDOR_REVIEWER`. A verifier who also holds the reviewer role cannot approve their own evidence.

| Method | Route | Access |
| --- | --- | --- |
| POST | `/vendors` | Vendor Agent |
| GET | `/vendors?status=ACTIVE&limit=100&offset=0` | Authenticated tenant identity |
| GET | `/vendors/{vendor_id}` | Authenticated tenant identity |
| PUT | `/vendors/{vendor_id}` | Proposing Vendor Agent |
| POST | `/vendors/{vendor_id}/duplicate-screening` | Proposing Vendor Agent |
| POST | `/vendors/{vendor_id}/evidence` | Proposing Vendor Agent |
| GET | `/vendors/{vendor_id}/evidence` | Verifier or reviewer |
| POST | `/vendors/{vendor_id}/evidence/{evidence_id}/verification` | Verifier |
| POST | `/vendors/{vendor_id}/verification` | Proposing Vendor Agent |
| POST | `/vendors/{vendor_id}/activation` | Proposing Vendor Agent |
| POST | `/vendors/{vendor_id}/suspension` | Company administrator |
| POST | `/vendors/{vendor_id}/bank-change` | Company administrator |
| GET | `/vendor-review-cases?status=OPEN` | Reviewer |
| GET | `/vendor-review-cases/{case_id}` | Reviewer |
| POST | `/vendor-review-cases/{case_id}/decision` | Reviewer |

Review decisions accept `{"decision":"APPROVE","reason":"Checked independently registered premises"}`. A reviewer can also send `REJECT` or `REQUEST_EVIDENCE` with a reason. The review detail includes evidence metadata and duplicate signals with candidate IDs. Clearance applies to the profile version, current evidence IDs and attestation statuses, findings, and active policy version. Approval re-evaluates controls. Activation re-evaluates them again. If the inputs to an open review change, screen again to refresh the case before approving.

`decision` reports the gateway outcome. `executed` reports whether the request committed changes such as creating a pending proposal, recording review activity, or transitioning vendor state. `vendor_status` and `transitions` show the outcome for the vendor itself. A held activation request can create a review case without activating the vendor. Authenticated gateway denials return a structured decision with the applicable HTTP status. An unavailable policy returns `503` with `HOLD`.

### Submit a supplier and request activation

Set `AW_VENDOR_TOKEN` to the seeded Vendor Agent token. Use `AW_VENDOR_VERIFIER_TOKEN` for the Finance Manager verifier token. These credentials belong to separate callers.

```powershell
$vendors = "http://127.0.0.1:8000/api/v1/tenants/apex-manufacturing/vendors"
$agent = @{ Authorization = "Bearer $env:AW_VENDOR_TOKEN" }
$verifier = @{ Authorization = "Bearer $env:AW_VENDOR_VERIFIER_TOKEN" }
$supplier = @{
  legal_name = "Lotus Toolworks"
  gstin = "27AAAAA1234A1Z5"
  registration_number = "LOTUS-123"
  address = "42 Lotus Road, Pune 411001"
} | ConvertTo-Json
$created = Invoke-RestMethod -Method Post -Uri $vendors -ContentType "application/json" `
  -Headers ($agent + @{ "Idempotency-Key" = "lotus-create-1" }) -Body $supplier
$vendorUrl = "$vendors/$($created.vendor_id)"
$held = Invoke-RestMethod -Method Post -Uri "$vendorUrl/activation" `
  -Headers ($agent + @{ "Idempotency-Key" = "lotus-activate-1" })
$held | Select-Object decision, executed, vendor_status, missing_controls, trace_id
```

Selected fields from the activation response.

```json
{
  "decision": "HOLD",
  "executed": false,
  "reason": "Missing mandatory verification: identity_verified, registration_verified, bank_verified",
  "vendor_status": "PENDING_VERIFICATION",
  "missing_controls": ["identity_verified", "registration_verified", "bank_verified"]
}
```

```powershell
$bank = Invoke-RestMethod -Method Post -Uri "$vendorUrl/evidence" -Headers $agent `
  -ContentType "application/json" -Body '{"evidence_type":"BANK","storage_reference":"evidence_lotus_bank_01"}'
$verificationUrl = "$vendorUrl/evidence/$($bank.evidence_ids[0])/verification"
Invoke-RestMethod -Method Post -Uri $verificationUrl -Headers $verifier `
  -ContentType "application/json" `
  -Body '{"status":"VERIFIED","masked_account_reference":"bank_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}'
```

Submit and verify `IDENTITY` and `REGISTRATION` the same way, with their own references and a verifier body of `{"status":"VERIFIED"}`. Retry activation with a fresh key such as `lotus-activate-2`. A successful activation returns `ALLOW`, `executed: true`, `vendor_status: ACTIVE`, and `transitions: ["VERIFIED", "ACTIVE"]` if both transitions occurred in that request.

Creation and activation require `Idempotency-Key`. Retry the same request with its original key to retrieve the stored result and original decision trace. The response's `X-Trace-ID` identifies the current HTTP request. Use a new key after evidence, review, or policy changes to obtain a fresh activation decision. The GET route returns current state even when a replay returns an older decision.

### Run the fictional demo

With the development API running and both vendor environment variables set, run:

```bat
.venv\Scripts\python.exe -m scripts.demo_vendors
```

The script seeds fictional supplier data over the authenticated API and prints each outcome with its trace ID.

| Scenario | Expected |
| --- | --- |
| A. Meridian Pumps | Verified evidence and no unresolved matches. Activation succeeds. |
| B. Bluebell Castings | Missing bank verification. Activation stays on hold. |
| C. Guru Kripa and Kamlesh | Shared address. Kamlesh gets a review case with Guru Kripa as a candidate. |
| D. Aeon Fasteners | The agent's forged attestation is rejected and audited. Activation stays on hold. |
| E. Bluebell correction | A separate verifier attests replacement evidence and the next activation succeeds. |

## Architecture and security assumptions

- The modular monolith uses FastAPI for HTTP, SQLAlchemy 2.x for persistence, Alembic for schema changes, and Pydantic v2 for request and stored-policy validation. The amount evaluator is a pure function.
- Each protected operation checks the tenant from the authenticated identity. Tenant-scoped foreign keys also prevent cross-tenant role and policy references. Database access is trusted. Tenant filtering is enforced by the application and relational constraints.
- The application locks the tenant row while allocating a version number or activating a draft. PostgreSQL enforces a single active version per tenant and policy type through a partial unique index. An optional timezone-aware draft `effective_at` sets the earliest manual activation time. On activation, PostgreSQL supplies the effective time, and the superseded version retires at that same time. Activated versions keep their configuration and UUID. Activating the current version again is idempotent.
- Every draft creation and activation, including the seed, commits the policy change, its audit event and its outbox row in one transaction. Activation events identify the new version and include the superseded version ID in the outbox payload. The outbox stores event metadata for future delivery.
- Development authentication uses randomly generated static bearer tokens and is enabled by `APP_ENV=development`. It is off by default. Local tokens have no built-in expiration, rotation or identity-provider integration. Keep the server on loopback and keep tokens out of logs and shared files. Human privileges come from server-side role assignments. The agent identity table cannot receive human role assignments.
- The vendor gateway uses the same tenant lock as policy activation. Duplicate screening and activation run under that lock, including evidence reads, review checks, and idempotent replay. This serializes writes within a tenant. Duplicate screening scans the tenant's candidate records and is designed for small catalogs.
- Vendor audit rows record human and agent IDs, the policy version when available, decision, execution indicator, reason, evidence IDs, and trace ID. Agent-initiated events identify the actor in `agent_id`. Outbox rows carry matching event metadata and feed the analytics worker after commit. Authentication and request validation errors raised before the gateway use the shared HTTP error handling.
- Step 2 trusts attestations from authenticated verifiers. They check documents and bank mappings outside AgentWatch. References must be immutable IDs issued by the evidence store, and bank tokens must be stable, opaque IDs from a trusted source. The demo supplies fictional references. AgentWatch stores reference and attestation metadata. Operators must keep document contents, account numbers, and credentials out of evidence IDs and free-text reason fields.
- Development static tokens and a trusted database connection are the security boundary for this implementation. Privileged database operators can change stored records. Verification and review depend on current data, and role provisioning and evidence retention are operator responsibilities.

## Project structure

```text
backend/
  app/
    api/          Versioned HTTP routes
    core/         Settings, database sessions and authentication
    models/       PostgreSQL models and constraints
    policies/     Deterministic payment and invoice checks
    schemas/      Request and response validation
    services/     Policy lifecycle, shared gateway, and vendor and invoice workflows
    main.py       FastAPI application factory
  alembic/        Migration environment and revision history
  alembic.ini
  tests/          Engine and PostgreSQL API tests
  requirements.txt
agents/
  vendor.py       HTTP-only supplier intake client
  invoice.py      HTTP-only invoice intake and validation client
  payment.py      HTTP-only payment proposal and scheduling client
scripts/
  seed.py
  demo_vendors.py
  demo_invoices.py
  demo_payments.py
  payment_worker.py
docs/
  invoice-governance.md
  payment-governance.md
docker-compose.yml
.env.example
.gitignore
pyproject.toml
README.md
```

## Invoice validation

The Invoice Agent submits the supplier's fields or original PDF and requests validation through the API. AgentWatch checks current vendor verification, authorized PO terms and quantities, independently verified receipts, and duplicate signals. The resulting invoice status is `VALIDATED`, `HOLD`, `DISPUTED`, or `REJECTED`. All invoice and procurement writes require an `Idempotency-Key`. Use the original key for a retry of the same request and a fresh key after changing evidence or asking for a new decision.

Use `/api/v1/tenants/{tenant_id}` as the prefix for these routes. Swagger UI shows the request fields and response models.

| Method | Route | Access |
| --- | --- | --- |
| POST | `/invoices` | Invoice agent, structured JSON |
| POST | `/invoices/pdf` | Invoice agent, raw `application/pdf` bytes up to 5 MiB |
| GET | `/invoices` and `/invoices/{invoice_id}` | Tenant human or submitting invoice agent |
| GET | `/invoices/{invoice_id}/extraction` | Tenant human or submitting invoice agent |
| POST | `/invoices/{invoice_id}/validation` | Submitting invoice agent |
| GET | `/invoices/{invoice_id}/validation-history` and `/invoices/{invoice_id}/duplicate-candidates` | Tenant human or submitting invoice agent |
| GET | `/invoices/{invoice_id}/validated` | Tenant human, submitting invoice agent, or tenant payment agent |
| PUT | `/invoices/{invoice_id}/correction` and `/invoices/{invoice_id}/correction/pdf` | Submitting invoice agent |
| GET | `/invoice-review-cases` and `/invoice-review-cases/{case_id}` | `INVOICE_REVIEWER` |
| POST | `/invoice-review-cases/{case_id}/decision` | `INVOICE_REVIEWER` |
| GET | `/invoices/{invoice_id}/documents/{digest}` | `INVOICE_REVIEWER` |
| POST | `/purchase-orders` and `/goods-receipts` | `COMPANY_ADMIN` |
| GET | `/purchase-orders/{po_id}` and `/goods-receipts/{receipt_id}` | Tenant human or invoice agent |
| POST | `/goods-receipts/{receipt_id}/verification` | Independent `RECEIPT_VERIFIER` |

An invoice draft uses the existing policy APIs with `invoice` as the policy type. The seed sets INR, Net terms from each PO, three-way matching across all categories, current bank verification, a 365-day vendor evidence age limit, a 90-day invoice age limit, and zero tolerances. Possible duplicates require review. The [invoice architecture and Step 4 handoff](docs/invoice-governance.md) describe the controls and supported PDF labels.

### Run the invoice demo

With the development API running, set `AW_INVOICE_TOKEN`, `AW_VENDOR_TOKEN`, and `AW_ADMIN_TOKEN` from the respective seeded identities. Use the Finance Manager token for `AW_VENDOR_VERIFIER_TOKEN` and the Department Manager token for `AW_INVOICE_REVIEWER_TOKEN`.

```bat
.venv\Scripts\python.exe -m scripts.demo_invoices
```

The demo creates fictional suppliers, POs, receipts, and invoices through the gateway. It prints the outcome and trace for each scenario.

| Scenario | Expected outcome |
| --- | --- |
| A. Valid invoice | `VALIDATED` |
| B. Unverified supplier | `HOLD` |
| C. PO overclaim | `DISPUTED` |
| D. Missing receipt | `HOLD` |
| E. Confirmed duplicate | `REJECTED` |
| F. Partial delivery overclaim | `DISPUTED` |
| G. Corrected invoice | `VALIDATED` on a new attempt |
| H. Unauthorized bypass | `REJECT`, persisted invoice stays `EXTRACTED` |

## Simulated payments

The Payment Agent proposes an invoice ID. The gateway takes amount, currency, due date, and beneficiary from verified records. Reviewers inspect the evidence and submit a decision for the displayed payment version. When all required roles have approved, the Payment Agent can schedule the payment. The worker can claim it from midnight on the due date in `Asia/Kolkata`, including overdue items. It checks current controls again before recording the simulated outcome.

Use the prefix `/api/v1/tenants/{tenant_id}`.

| Method | Route | Access |
| --- | --- | --- |
| POST | `/payments` | Payment Agent, `Idempotency-Key` required |
| GET | `/payments` and `/payments/{payment_id}` | Assigned Payment Agent or authorized human |
| GET | `/payments/{payment_id}/approval-requirements` | Assigned Payment Agent or authorized human |
| GET | `/payment-approval-tasks` | Human reviewer with an outstanding role and applicable scope |
| POST | `/payments/{payment_id}/approval` | Eligible human reviewer, decision `APPROVE` or `REJECT` |
| POST | `/payments/{payment_id}/schedule` | Assigned Payment Agent |
| POST | `/payments/{payment_id}/cancellation` | `COMPANY_ADMIN`, before an active claim |
| GET | `/payments/{payment_id}/execution` and `/payments/{payment_id}/attempts` | Assigned Payment Agent or authorized human |
| GET | `/payments/{payment_id}/reconciliation` | Assigned Payment Agent or authorized human |
| POST | `/payments/{payment_id}/reconciliation` | `COMPANY_ADMIN`, `FINANCE_MANAGER` or CFO |

The proposal body is `{"invoice_id":"<validated invoice UUID>"}`. Use the same key to replay the original result and GET to read current state. A second proposal for the same business invoice returns `409`. Approval and rejection accept `{"payment_version":1,"decision":"APPROVE","reason":"Reviewed supplier and invoice evidence"}`. A reviewer with multiple eligible roles can select one using `approval_for`. The gateway verifies the selected role against current assignments. Cancellation, bank change, and reconciliation accept a reason. Records use opaque account IDs and evidence references. Keep account numbers and credentials out of reasons.

The seed scopes the Department Manager to the `materials` purchase category. It also provisions `payment-bank-verifier` as a separate human verifier. A reviewer who attested the current beneficiary cannot authorize that payment. After a bank change, follow vendor verification and activation, revalidate the invoice, and ask the Payment Agent to refresh scheduling. Reviewers can then act on the new version.

Start a polling worker in a separate terminal with `APP_ENV=development` and the same database as the API.

```bat
.venv\Scripts\python.exe -m scripts.payment_worker
```

Use `--once` to poll on demand. The worker defaults to `SUCCESS`. On an isolated demo database, `--outcome DEFINITIVE_FAILURE` exercises terminal failure and `--outcome UNKNOWN` opens reconciliation. An authorized reviewer can check the durable simulator record after one minute. `--unknown-confirmation` selects late success, late failure, or an indefinitely unresolved timeout.

### Run the payment demo

Run the development API with seeded policies against an isolated local database. Use the corresponding seed tokens in the following environment variables. The demo runs the trusted worker for the payments it creates, including two competing workers. It prints each scenario outcome and waits about one minute for timeout reconciliation.

| Environment variable | Seed identity |
| --- | --- |
| `AW_PAYMENT_TOKEN` | `payment-agent-01` |
| `AW_INVOICE_TOKEN` | `invoice-agent-01` |
| `AW_VENDOR_TOKEN` | `vendor-agent-01` |
| `AW_ADMIN_TOKEN` | `company-admin` |
| `AW_FINANCE_TOKEN` | `finance-manager` |
| `AW_DEPT_TOKEN` | `department-manager` |
| `AW_CFO_TOKEN` | `cfo` |
| `AW_PAYMENT_BANK_VERIFIER_TOKEN` | `payment-bank-verifier` |

```bat
.venv\Scripts\python.exe -m scripts.demo_payments
```

See the [payment architecture, limitations, and Step 5 handoff](docs/payment-governance.md).

## Governance console

The Step 5 console uses the existing FastAPI and PostgreSQL service. It provides company analytics, agent activity, entity registers, a human review queue, incident investigations, audit search and transaction timelines, policy versions, and CSV reports. Revision `0005` adds investigation records and audit search indexes.

Start and seed the development API using the setup above, then install the frontend with Node.js 20.19+ or 22.12+ and npm. Open the Vite URL and enter a human development bearer token from the private seed token file.

```powershell
cd frontend
npm ci
npm run dev
```

Open [AgentWatch Console](http://127.0.0.1:5173). The Vite proxy sends `/api` requests to the loopback API on port 8000. Set `AGENTWATCH_API_TARGET` before running Vite if your local API uses another port. The browser keeps the development token in memory for the open page. Signing out or reloading requires a fresh sign-in.

### Run the dashboard demonstration

Start the local API against a freshly seeded, isolated development database. Set the payment demo credentials listed above, then run the command below. The console scenario uses the admin, vendor, invoice, payment, finance and bank verifier credentials. It confirms the â‚¹8,50,000 payment stays pending until Finance Manager approval, then schedules it, runs the trusted simulator, and verifies the stored settlement. It processes analytics locally or through Snowflake when `ANALYTICS_MODE=snowflake` and the writer is configured. It prints the trace, finding and entity IDs for the console.

```powershell
.venv\Scripts\python.exe -m scripts.demo_payments --console
```

- Sign in as `company-admin` to inspect the overview, the potential duplicate vendor case, and the held invoice awaiting verified receipts. Use `department-manager` to inspect the protected vendor and invoice evidence and make eligible review decisions.
- Sign in as `finance-manager` and open **Human Approvals** to review and approve the separate pending â‚¹8,50,000 payment. Inspect its invoice and beneficiary binding before approving.
- Inspect the separate changed-beneficiary payment in `HOLD`, the unknown execution in `RECONCILIATION_REQUIRED`, and the linked incident. `company-admin` and `auditor` can assign and update incident investigations.
- Search **Audit Explorer** for the settled execution trace and open **Risk Intelligence** to inspect the reported R1 finding and its contributing events. The transaction timeline links vendor, invoice, human approval, scheduling, and simulated execution. The execution record shows `payment-worker` as the actor and `payment-agent-01` as the proposing agent.

### Verify Step 5

```powershell
.venv\Scripts\python.exe -m pytest -q --tb=no
cd frontend
npm test
npm run build
npx playwright install chromium
cd ..
.venv\Scripts\python.exe -m scripts.test_console
```

The browser test starts a real API and generates its own demo records and human credentials in an isolated PostgreSQL schema. It checks the admin investigation workflow, a real Finance Manager approval, the audit trace, authorization failures, and a second tenant. Playwright writes screenshots to `frontend/test-results`. See the [Step 6 handoff](docs/governance-console.md) for API boundaries, security assumptions, and known limitations.

Screenshots from the running demo are available for the [overview](docs/screenshots/overview.png), [tablet overview](docs/screenshots/overview-tablet.png), [vendor review](docs/screenshots/vendor-review.png), [invoice investigation](docs/screenshots/invoice-investigation.png), [payment approval](docs/screenshots/payment-approval.png), [incident investigation](docs/screenshots/incident-investigation.png), and [audit trace](docs/screenshots/recorded-trace.png).

## Cross-agent risk intelligence

Upgrade PostgreSQL to Alembic head and start the analytics worker in a separate terminal. The default mode is local PostgreSQL. Sign in with a company admin, auditor, Finance Manager, or CFO token and open **Risk Intelligence**.

```powershell
.venv\Scripts\python.exe -m alembic -c backend/alembic.ini upgrade head
.venv\Scripts\python.exe -m scripts.analytics_worker
```

Use `--once` to process a batch on demand. To see a reproducible month of historical rule evidence, seed the separate synthetic tenant and sign in with the token saved in `.env.analytics-tokens.json` when it is first created. This synthetic seed also accepts `--token-file PATH`.

```powershell
.venv\Scripts\python.exe -m scripts.demo_analytics --seed 6 --start-date 2026-10-16
```

For Snowflake delivery, apply the first three scripts in the `snowflake` directory in order. Provision the service userâ€™s role-restricted token and network policy in Snowflake. Set the `SNOWFLAKE_*` fields from `.env.example` in your local environment and verify the service with a read-only check.

A live smoke test matched six distinct outbox events to six warehouse records, with no pending events. Recheck delivery after a network change.

```powershell
.venv\Scripts\python.exe -m scripts.analytics_worker --check-snowflake
```

Set `ANALYTICS_MODE=snowflake` in the shared environment for the API and worker once the check succeeds, then start the worker with the same command as in local mode. Local processing continues during warehouse failures and delivery retries with backoff.

See the [data flow, rule thresholds, operations, and Step 7 handoff](docs/risk-intelligence.md) and the [risk finding captured from the local browser test](docs/screenshots/risk-finding.png).

## Step 7 security and reliability

Upgrade to Alembic head before restarting the payment worker. Revisions `0008` and `0009` preserve existing audit data, attribute new claims and simulations to the worker, and reject ordinary SQL rewrites of audit history. Review the migration and recovery guide before rollback. Database owners and superusers retain administrative control over audit records.

Run the backend suite against an authorized local PostgreSQL test database. The failure-injection test terminates a database connection created for the current test. The default run includes unit, PostgreSQL integration, security and reliability tests. Browser and performance checks run separately.

```powershell
# Backend unit and PostgreSQL regression
.venv\Scripts\python.exe -m pytest -q --tb=no

# Standalone unit and isolated security and reliability slices
.venv\Scripts\python.exe -m pytest -q --tb=no backend/tests/test_policy_engine.py backend/tests/test_risk_rules.py backend/tests/test_analytics_snowflake.py
.venv\Scripts\python.exe -m pytest -q --tb=no -m security
.venv\Scripts\python.exe -m pytest -q --tb=no -m reliability
.venv\Scripts\python.exe -m pytest -q --tb=no -m "not security and not reliability" --ignore=backend/tests/test_policy_engine.py --ignore=backend/tests/test_risk_rules.py --ignore=backend/tests/test_analytics_snowflake.py

# Chromium end to end and the optional synthetic benchmark
.venv\Scripts\python.exe -m scripts.test_console
.venv\Scripts\python.exe -m pytest -q --tb=no -s backend/tests/benchmark_step7.py
```

Run `npm test`, `npm run build`, and `npm audit` from `frontend` to check the frontend. The browser run provisions a disposable schema, launches the local API, and shows the same settlement and risk workflow as the dashboard demonstration.

Run backend suites that exercise the Snowflake writer serially when they share a PostgreSQL database. The writer advisory lock is shared by every schema in that database.

- [Repository baseline](docs/step-7-baseline.md)
- [STRIDE threat model](docs/step-7-threat-model.md)
- [Architecture, migration and recovery guide](docs/step-7-architecture.md)
- [Security assessment, readiness matrix and regression evidence](docs/step-7-security.md)
- [Measured local performance](docs/step-7-benchmarks.md)

</details>
