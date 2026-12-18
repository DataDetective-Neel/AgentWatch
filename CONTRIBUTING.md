# Contributing to AgentWatch

Start with the [README](README.md) and [development guide](docs/development.md). Open an issue for substantial changes so the intended behavior and scope can be discussed.

## Development workflow

1. Create a focused branch from `main`.
2. Keep credentials, private tokens, database exports, and real financial data out of commits, logs, screenshots, and issue reports. Use fictional demo records.
3. Implement the change and update relevant documentation. Preserve tenant isolation, independent approvals, policy history, and atomic audit/outbox writes.
4. Run checks appropriate to the change using the development guide. Backend integration tests require a disposable PostgreSQL database with schema-creation permissions. Frontend changes should pass `npm test` and `npm run build` in `frontend`; workflow changes should also run the browser scenarios.
5. Open a pull request describing the problem, resulting behavior, validation performed, and any migration or operational impact.

For bugs, include reproduction steps, expected and actual behavior, environment details, and redacted error output. For security concerns, follow [SECURITY.md](SECURITY.md).
