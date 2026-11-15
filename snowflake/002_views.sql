USE ROLE SYSADMIN;
USE SCHEMA AGENTWATCH_DB.ANALYTICS;

CREATE OR REPLACE SECURE VIEW NORMALIZED_AGENT_EVENTS COPY GRANTS AS
SELECT r.tenant_id,
       r.event_id,
       r.schema_version,
       r.event_timestamp,
       r.received_at AS ingested_at,
       AS_VARCHAR(r.raw_payload:trace_id) AS trace_id,
       AS_VARCHAR(r.raw_payload:correlation_id) AS correlation_id,
       AS_VARCHAR(r.raw_payload:event_type) AS event_type,
       AS_VARCHAR(r.raw_payload:actor_id) AS actor_id,
       AS_VARCHAR(r.raw_payload:actor_type) AS actor_type,
       AS_VARCHAR(r.raw_payload:agent_id) AS agent_id,
       AS_VARCHAR(r.raw_payload:agent_kind) AS agent_kind,
       AS_VARCHAR(r.raw_payload:action) AS action,
       AS_VARCHAR(r.raw_payload:decision) AS decision,
       AS_VARCHAR(r.raw_payload:outcome) AS outcome,
       AS_BOOLEAN(r.raw_payload:executed) AS executed,
       AS_VARCHAR(r.raw_payload:policy_version_id) AS policy_version_id,
       AS_VARCHAR(r.raw_payload:vendor_id) AS vendor_id,
       AS_VARCHAR(r.raw_payload:invoice_id) AS invoice_id,
       AS_VARCHAR(r.raw_payload:payment_id) AS payment_id,
       AS_ARRAY(r.raw_payload:evidence_refs) AS evidence_refs,
       AS_OBJECT(r.raw_payload:metadata) AS metadata
FROM RAW_AGENT_EVENTS AS r
WHERE r.schema_version = 1
  AND EXISTS (
      SELECT 1 FROM ANALYST_TENANT_ACCESS AS a
      WHERE a.role_name = CURRENT_ROLE() AND a.tenant_id = r.tenant_id
  )
QUALIFY ROW_NUMBER() OVER (
    PARTITION BY r.tenant_id, r.event_id ORDER BY r.received_at, r.payload_hash
) = 1;

CREATE OR REPLACE SECURE VIEW RISK_FINDINGS COPY GRANTS AS
WITH snapshots AS (
    SELECT tenant_id, event_id, event_timestamp, ingested_at, metadata:finding AS finding
    FROM NORMALIZED_AGENT_EVENTS
    WHERE event_type = 'RISK_FINDING_CREATED' AND IS_OBJECT(metadata:finding)
    QUALIFY ROW_NUMBER() OVER (
        PARTITION BY tenant_id, AS_VARCHAR(metadata:finding.finding_id)
        ORDER BY event_timestamp DESC, ingested_at DESC, event_id DESC
    ) = 1
), latest_incidents AS (
    SELECT tenant_id, AS_VARCHAR(metadata:incident_id) AS incident_id, outcome, event_timestamp
    FROM NORMALIZED_AGENT_EVENTS
    WHERE event_type IN ('INCIDENT_OPEN', 'INCIDENT_UPDATE') AND outcome IS NOT NULL
    QUALIFY ROW_NUMBER() OVER (
        PARTITION BY tenant_id, AS_VARCHAR(metadata:incident_id)
        ORDER BY event_timestamp DESC, ingested_at DESC, event_id DESC
    ) = 1
)
SELECT s.tenant_id,
       AS_VARCHAR(s.finding:finding_id) AS finding_id,
       AS_VARCHAR(s.finding:rule_id) AS rule_id,
       AS_INTEGER(s.finding:rule_version) AS rule_version,
       AS_VARCHAR(s.finding:severity) AS severity,
       AS_INTEGER(s.finding:risk_score) AS risk_score,
       AS_OBJECT(s.finding:related_entity_ids) AS related_entity_ids,
       AS_ARRAY(s.finding:contributing_event_ids) AS contributing_event_ids,
       AS_ARRAY(s.finding:contributing_agents) AS contributing_agents,
       AS_VARCHAR(s.finding:explanation) AS explanation,
       TO_TIMESTAMP_TZ(REPLACE(AS_VARCHAR(s.finding:detected_at), 'Z', '+00:00'), 'AUTO') AS detected_at,
       COALESCE(i.outcome, AS_VARCHAR(s.finding:status)) AS status,
       AS_VARCHAR(s.finding:incident_id) AS incident_id
FROM snapshots AS s
LEFT JOIN latest_incidents AS i ON s.tenant_id = i.tenant_id
    AND AS_VARCHAR(s.finding:incident_id) = i.incident_id
    AND i.event_timestamp >= s.event_timestamp;

CREATE OR REPLACE SECURE VIEW EVENT_ACTIVITY_DAILY COPY GRANTS AS
SELECT tenant_id, TO_DATE(CONVERT_TIMEZONE('UTC', event_timestamp)) AS event_date,
       agent_kind, event_type, COUNT(*) AS event_count
FROM NORMALIZED_AGENT_EVENTS
GROUP BY tenant_id, event_date, agent_kind, event_type;

CREATE OR REPLACE SECURE VIEW RISK_ACTIVITY_DAILY COPY GRANTS AS
SELECT tenant_id, TO_DATE(CONVERT_TIMEZONE('UTC', detected_at)) AS detection_date,
       rule_id, severity, COUNT(*) AS finding_count
FROM RISK_FINDINGS
GROUP BY tenant_id, detection_date, rule_id, severity;
