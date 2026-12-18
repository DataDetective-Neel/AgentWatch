# AgentWatch

### Policy enforcement and human oversight for financial AI agents

[![Verify workflows](https://github.com/DataDetective-Neel/AgentWatch/actions/workflows/verify.yml/badge.svg?branch=main)](https://github.com/DataDetective-Neel/AgentWatch/actions/workflows/verify.yml)
![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![React · TypeScript](https://img.shields.io/badge/React-TypeScript-149ECA?logo=react&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-4169E1?logo=postgresql&logoColor=white)

AgentWatch is a reference implementation for governing AI agents across supplier onboarding, invoice validation, and simulated payments. It combines a policy gateway, independent human approvals, an audit trail, and cross-agent risk analysis in one review console.

**Who verified the new bank account before the payment went out?**

An invoice can match a purchase order while the money is headed to the wrong account. AgentWatch checks the supplier, receipt, beneficiary and approval history before a simulated payment can proceed.

[Watch the demo](docs/AgentWatch.mp4) · [Explore the console](docs/governance-console.md) · [Inspect risk rules](docs/risk-intelligence.md) · [Host on Lightsail](docs/hosting.md)

![AgentWatch governance dashboard showing activity and decisions](docs/screenshots/overview.png)

## Capabilities

- **Supplier governance:** evidence verification, duplicate screening, independent review, and beneficiary change controls.
- **Invoice validation:** purchase order and receipt matching, duplicate detection, and evidence-based holds.
- **Payment oversight:** role-based approval thresholds, separation of duties, scheduled simulation, and reconciliation.
- **Traceable decisions:** tenant-scoped access, versioned policies, audit events, and transaction timelines.
- **Risk intelligence:** six explainable correlation rules, local analytics, and optional Snowflake delivery.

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

Install Docker Desktop with Compose v2 and Node.js 22.12 or newer. Start Docker Desktop, clone the repository, then run:

```powershell
git clone https://github.com/DataDetective-Neel/AgentWatch.git
cd AgentWatch
.\setup.bat
```

Run `.\launch.bat` on subsequent starts. Open [the console](http://127.0.0.1:8000/) and use a human token from `private/tokens.json` on a fresh install. Existing credentials are preserved.

New installs use local analytics. [Configure Snowflake](docs/risk-intelligence.md) for warehouse delivery. Queries can consume credits. This demo never sends real funds.

## Documentation

| Guide | Contents |
| --- | --- |
| [Development](docs/development.md) | Manual setup, API examples, tests, workers, and demo scenarios |
| [Governance console](docs/governance-console.md) | Review workflows, access boundaries, and screenshots |
| [Invoice governance](docs/invoice-governance.md) | Extraction, matching, evidence, and review controls |
| [Payment governance](docs/payment-governance.md) | Approvals, simulation, scheduling, and reconciliation |
| [Risk intelligence](docs/risk-intelligence.md) | Correlation rules, analytics, and Snowflake configuration |
| [Deployment](docs/hosting.md) | Lightsail hosting and private tunnel configuration |
| [Architecture and recovery](docs/step-7-architecture.md) | Migrations, backups, and restoration |
| [Security assessment](docs/step-7-security.md) | Threats, readiness, validation evidence, and limitations |

## Project structure

```text
agents/       HTTP clients for vendor, invoice, and payment agents
backend/      FastAPI gateway, domain services, migrations, and tests
frontend/     React and TypeScript governance console
scripts/      Seed data, workers, demos, and verification tools
snowflake/    Warehouse schema, views, grants, and data quality checks
docs/         Architecture, operational guides, and demo screenshots
```

## Project status

AgentWatch is a development and demonstration project. Payments are simulated; it never sends real funds. The security assessment documents current limitations and deployment requirements. PostgreSQL is the transactional source of truth; Snowflake is optional and used for analytics.

The [verification workflow](https://github.com/DataDetective-Neel/AgentWatch/actions/workflows/verify.yml) runs backend tests, a disposable database recovery check, frontend tests and build, and Chromium browser scenarios. See the [development guide](docs/development.md#run-tests) to run checks locally.

## Contributing and support

Read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a change. Use the issue templates for reproducible bugs and focused feature proposals. Report suspected vulnerabilities through the process in [SECURITY.md](SECURITY.md).
