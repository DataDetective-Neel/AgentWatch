-- Run with the raw table owner's role and set the session variable to the authorized tenant ID.
USE WAREHOUSE AGENTWATCH_WH;
USE SCHEMA AGENTWATCH_DB.ANALYTICS;
SET TENANT_ID = 'replace-with-authorized-tenant';

-- All checks return zero rows when healthy.
SELECT tenant_id, event_id, COUNT(*) AS event_count, COUNT(DISTINCT payload_hash) AS hash_count
FROM RAW_AGENT_EVENTS
WHERE tenant_id = $TENANT_ID
GROUP BY tenant_id, event_id
HAVING COUNT(*) > 1;

SELECT tenant_id, event_id
FROM RAW_AGENT_EVENTS
WHERE tenant_id = $TENANT_ID
  AND (
      schema_version <> 1
      OR AS_INTEGER(raw_payload:schema_version) IS DISTINCT FROM schema_version
      OR AS_VARCHAR(raw_payload:event_id) IS DISTINCT FROM event_id
      OR AS_VARCHAR(raw_payload:tenant_id) IS DISTINCT FROM tenant_id
      OR TRY_TO_TIMESTAMP_TZ(REPLACE(AS_VARCHAR(raw_payload:event_timestamp), 'Z', '+00:00'), 'AUTO')
            IS DISTINCT FROM event_timestamp
      OR AS_VARCHAR(raw_payload:event_type) IS NULL
      OR NOT REGEXP_LIKE(payload_hash, '[0-9a-f]{64}')
  );

WITH findings AS (
    SELECT tenant_id, event_id, raw_payload:metadata.finding AS finding
    FROM RAW_AGENT_EVENTS
    WHERE tenant_id = $TENANT_ID AND AS_VARCHAR(raw_payload:event_type) = 'RISK_FINDING_CREATED'
)
SELECT tenant_id, event_id
FROM findings
WHERE AS_VARCHAR(finding:finding_id) IS NULL
   OR COALESCE(AS_VARCHAR(finding:rule_id), '') NOT IN ('R1', 'R2', 'R3', 'R4', 'R5', 'R6')
   OR COALESCE(AS_INTEGER(finding:risk_score), -1) NOT BETWEEN 0 AND 100
   OR AS_VARCHAR(finding:incident_id) IS NULL
   OR TRY_TO_TIMESTAMP_TZ(REPLACE(AS_VARCHAR(finding:detected_at), 'Z', '+00:00'), 'AUTO') IS NULL
   OR COALESCE(ARRAY_SIZE(AS_ARRAY(finding:contributing_event_ids)), 0) = 0;
