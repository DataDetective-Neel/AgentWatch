# Governance console handoff

Step 5 adds the React console and a tenant-scoped set of PostgreSQL read APIs. It follows the existing vendor, invoice, and payment state machines. It also adds a separate incident lifecycle for authorized investigators.

## API and data boundaries

- `GET /api/v1/session` returns the authenticated human identity, company, and role names. All console reads use the tenant from that identity. The backend checks it against the route parameter.
- `GET /dashboard/summary` aggregates protected gateway decisions, persisted entity states, pending reviews, and incident severity. `REQUIRES_REVIEW` contributes to the held total. Daily activity uses `Asia/Kolkata`. Date windows use event time for activity, the latest update for entity state metrics, and creation time for review and incident counts where available. These are current records inside the chosen window.
- `/dashboard/activity`, `/audit/events`, and `/audit/timeline/{kind}/{entity_id}` page over stored audit events with timestamp and ID ordering. An individual HTTP trace uses `/audit/traces/{trace_id}`. An invoice or payment timeline follows that specific invoice and its vendor, payment, and related procurement history where the event was linked. Vendor timelines start with that vendor’s recorded events.
- `/dashboard/reviews` gives administrators and auditors vendor and invoice case summaries. Protected evidence and decisions still use the original role-gated endpoints. Payment access uses the existing visibility and department scope checks. Approval always submits the displayed payment version to the existing gateway.
- An incident is opened from a persisted audit event. The source, tenant, and optional assignee are checked on the server. The status transition, outbox row, and audit record commit atomically. The update body can include the last observed `updated_at` to detect a stale assignment. Resolution notes are stored in the incident and audit history. The report excludes free-text notes.
- `/reports/{report}` exports audit, vendor verification, invoice validation, payment approval, and payment execution rows. `/reports/incidents` exports incident summaries. CSV exports omit bank account and document contents. Audit exports use an allowlisted projection and escape spreadsheet formulas.

## Security assumptions and limitations

- Development bearer tokens remain valid until their stored hashes are replaced. The app holds a token in memory and clears the session and query cache on sign-out or a rejected authenticated request. Use loopback services and private development tokens. Production authentication and delivery are separate deployment work.
- The console preserves paise values outside the safe integer range when the browser exposes the original JSON digits. Browsers without that capability disable approval when they cannot display the exact amount.
- Vendor and invoice review permissions, beneficiary verification, payment control revalidation, separation of duties, and reconciliation authority come from the existing backend. A company administrator needs the separately assigned reviewer role to decide a vendor or invoice case. Authorized reviewers can ask reconciliation to inspect the durable simulator result.
- Incident intake is manual and based on audit records. Classification defaults to a status or decision rule and can be selected by an authorized editor at intake. The notification count reflects persisted work and uses polling.
- The console uses opaque evidence references and masked bank references. Original invoice PDFs are available through the original invoice reviewer endpoint when present. Vendor evidence documents and supplier bank attestations depend on the preexisting evidence process.
- Historical audit payloads carry different sets of links. The available stages depend on the events and relationships recorded by the original workflow. Incident CSVs accept date and status filters and cap the result at 10,000 rows per export.
- Invoice and payment registers page 15 records at a time and use the existing detail APIs for validation, approval, and execution metadata. The payment schedule API returns the current schedule, with earlier operations available in the audit timeline.
- The browser flow runs under Chromium at desktop and tablet widths. PostgreSQL indexes support the main audit filters. High-volume performance and formal accessibility compliance remain unverified.

## Step 6 starting point

Use the existing audit IDs, trace IDs, and outbox event IDs as integration keys. Add new consumers after establishing retry, idempotency, and sensitive-field handling for the existing outbox. Keep any future evidence or risk signal tied to the tenant and the exact version of the underlying business record. Continue to apply payment authority, beneficiary binding, and reconciliation through the existing gateway.
