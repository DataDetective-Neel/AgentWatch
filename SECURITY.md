# Security policy

## Reporting a vulnerability

Please do not disclose exploitable vulnerabilities or credentials in public issues. Use [GitHub private vulnerability reporting](https://github.com/DataDetective-Neel/AgentWatch/security/advisories/new) if it is enabled. If unavailable, contact the maintainer through a private contact method listed on their [GitHub profile](https://github.com/DataDetective-Neel) to arrange secure disclosure before sharing technical details.

Include the affected commit, prerequisites, reproduction steps using fictional data, potential impact, and any suggested fix. Remove tokens and sensitive records from attachments.

## Scope and expectations

AgentWatch is a demonstration project with simulated payments. There is no published security support window or response-time guarantee. Start with the latest `main` when reproducing an issue.

Review the [threat model](docs/step-7-threat-model.md), [security assessment](docs/step-7-security.md), and [deployment guide](docs/hosting.md) before hosting an instance. Never commit `.env` files or private token files. Use isolated test databases for integration and recovery checks.
