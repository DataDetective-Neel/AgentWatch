# AgentWatch

AgentWatch is a FastAPI governance service. Apex Manufacturing Pvt. Ltd. uses its PostgreSQL-backed policy registry to look up payment approval requirements and govern vendor onboarding through an authenticated gateway.

## Run locally

Use Python 3.11 or newer and Docker with Compose v2. Run the commands from the repository root. The Windows commands below work in Command Prompt and PowerShell.

```bat
copy .env.example .env
```

Create `.env` once. Set a local password in it and update `DATABASE_URL` to match. URL-encode any reserved characters in the password portion of the URL. If port 5432 is in use, update `POSTGRES_PORT` and the port in `DATABASE_URL`.

```bat
py -3 --version
py -3 -m venv .venv
.venv\Scripts\python.exe -m pip install -r backend/requirements.txt
docker compose up -d --wait
.venv\Scripts\python.exe -m alembic -c backend/alembic.ini upgrade head
.venv\Scripts\python.exe -m scripts.seed
.venv\Scripts\python.exe -m uvicorn backend.app.main:create_app --factory --host 127.0.0.1 --port 8000
```

If `py -3 --version` shows Python 3.10 or older, select a newer installed version with the launcher. For example, use `py -3.11 -m venv .venv` if Python 3.11 is installed. On macOS or Linux, use `cp .env.example .env`, `python3 -m venv .venv` and `source .venv/bin/activate`, then use `python` for the module commands. Compose and the API bind to loopback in the examples.

If Alembic or the seed reports `database_url: Field required`, check that the repository root contains a file named `.env` with a `DATABASE_URL` entry. Both commands read the file from their working directory.

The seed creates the company, its human and agent identities, and active payment and vendor policies. Save the generated development tokens privately when the script prints them. The database stores token hashes, and rerunning the seed preserves existing credentials and policy versions.

On an existing Step 1 installation, upgrade to Alembic head before rerunning the seed with your existing tokens. Revision `0002` preserves the Step 1 policy history, audit events, and outbox events. Downgrade to `0001` is guarded once vendor governance data exists.

Open [Swagger UI](http://127.0.0.1:8000/docs) and use **Authorize** with a token from the seed. The [OpenAPI schema](http://127.0.0.1:8000/openapi.json) describes the request and response models.

## Run tests

```bat
.venv\Scripts\python.exe -m alembic -c backend/alembic.ini check
.venv\Scripts\python.exe -m pytest -q
```

Integration tests apply Alembic migrations to randomly named schemas in PostgreSQL and remove those schemas after each test. They use `DATABASE_URL` by default. Set `TEST_DATABASE_URL` to use a separate PostgreSQL database. The test account needs permission to create schemas there.

The suite covers payment amount boundaries and policy lifecycle, vendor evidence verification and correction, duplicate signals, reviewer decisions, unauthorized requests, tenant isolation, idempotent retries, and concurrent activation. Transaction tests make PostgreSQL reject outbox inserts and verify that the protected state and audit rows roll back.

## Initial payment policy

Amounts are denominated in INR. The cutoffs are inclusive and all values are evaluated to the paise.

| Amount | Required approval roles |
| --- | --- |
| Up to ₹50,000.00 | None by amount. All mandatory controls still apply. |
| Above ₹50,000.00 through ₹5,00,000.00 | Department Manager |
| Above ₹5,00,000.00 through ₹20,00,000.00 | Finance Manager |
| Above ₹20,00,000.00 | Finance Manager and CFO |

These are fictional company rules. The configuration stores the thresholds as integer paise and lists mandatory controls. The payment endpoint evaluates approval requirements and returns the controls for a future execution workflow.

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

Set `AW_PAYMENT_TOKEN` and `AW_ADMIN_TOKEN` in your shell using the seed output before running these examples. A request amount is a positive decimal string with up to two fractional digits. Use decimal notation such as `"850000.00"`.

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
- Vendor audit rows record human and agent IDs, the policy version when available, decision, execution indicator, reason, evidence IDs, and trace ID. Agent-initiated events identify the actor in `agent_id`. Outbox rows carry matching event metadata. Authentication and request validation errors raised before the gateway use the shared HTTP error handling. Outbox delivery is future work.
- Step 2 trusts attestations from authenticated verifiers. They check documents and bank mappings outside AgentWatch. References must be immutable IDs issued by the evidence store, and bank tokens must be stable, opaque IDs from a trusted source. The demo supplies fictional references. AgentWatch stores reference and attestation metadata. Operators must keep document contents, account numbers, and credentials out of evidence IDs and free-text reason fields.
- Development static tokens and a trusted database connection are the security boundary for this implementation. Privileged database operators can change stored records. Verification and review depend on current data, and role provisioning and evidence retention are operator responsibilities.

## Project structure

```text
backend/
  app/
    api/          Versioned HTTP routes
    core/         Settings, database sessions and authentication
    models/       PostgreSQL models and constraints
    policies/     Deterministic payment amount evaluator
    schemas/      Request and response validation
    services/     Policy lifecycle, authenticated gateway and vendor workflow
    main.py       FastAPI application factory
  alembic/        Migration environment and revision history
  alembic.ini
  tests/          Engine and PostgreSQL API tests
  requirements.txt
agents/
  vendor.py       HTTP-only supplier intake client
scripts/
  seed.py
  demo_vendors.py
docker-compose.yml
.env.example
.gitignore
pyproject.toml
README.md
```

## Step 3 integration handoff

1. Register protected invoice actions with the gateway using the authenticated agent kind and an active policy type.
2. Resolve the vendor by tenant and vendor ID in the same transaction as the protected action. Require current `ACTIVE` status at execution so a suspended vendor is ineligible. Use the same tenant lock to serialize the check with suspension. Carry the vendor ID and verification version into the decision and audit evidence.
3. Bind invoice and payment approvals to the exact operation, active policy version, and trusted control evidence. Use the audit outbox for downstream events and use idempotency keys for retried execution.
