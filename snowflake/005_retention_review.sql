-- Suggested baseline: review events received over 365 days ago for expiry.
-- Run as the table owner after setting the authorized tenant and its approved retention window.
-- Reconcile legal holds, linked finding evidence, and PostgreSQL replay/backlog before an owner deletes rows.
-- The table's one-day Time Travel setting controls recovery after deletion.
USE WAREHOUSE AGENTWATCH_WH;
USE SCHEMA AGENTWATCH_DB.ANALYTICS;
SET TENANT_ID = 'replace-with-authorized-tenant';
SET RETENTION_DAYS = 365;

SELECT tenant_id, COUNT(*) AS candidate_count,
       MIN(received_at) AS earliest_receipt_at, MAX(received_at) AS latest_receipt_at
FROM RAW_AGENT_EVENTS
WHERE tenant_id = $TENANT_ID AND received_at < DATEADD('day', -$RETENTION_DAYS, CURRENT_TIMESTAMP())
GROUP BY tenant_id;
