-- Use the Snowflake role that owns these objects if they already exist.
USE ROLE SYSADMIN;

CREATE WAREHOUSE IF NOT EXISTS AGENTWATCH_WH
    WAREHOUSE_SIZE = 'XSMALL'
    AUTO_SUSPEND = 60
    AUTO_RESUME = TRUE
    INITIALLY_SUSPENDED = TRUE;

CREATE DATABASE IF NOT EXISTS AGENTWATCH_DB;
CREATE SCHEMA IF NOT EXISTS AGENTWATCH_DB.ANALYTICS;
USE SCHEMA AGENTWATCH_DB.ANALYTICS;

-- shortcut: deduplication relies on the coordinated writer, use an enforced key before adding writers that bypass it.
CREATE TABLE IF NOT EXISTS RAW_AGENT_EVENTS (
    tenant_id VARCHAR(63) NOT NULL,
    event_id VARCHAR(36) NOT NULL,
    schema_version NUMBER(5, 0) NOT NULL,
    event_timestamp TIMESTAMP_TZ NOT NULL,
    received_at TIMESTAMP_TZ NOT NULL,
    raw_payload VARIANT NOT NULL,
    payload_hash VARCHAR(64) NOT NULL,
    CONSTRAINT raw_agent_events_pk PRIMARY KEY (tenant_id, event_id) NOT ENFORCED
) DATA_RETENTION_TIME_IN_DAYS = 1;

CREATE TABLE IF NOT EXISTS ANALYST_TENANT_ACCESS (
    role_name VARCHAR(255) NOT NULL,
    tenant_id VARCHAR(63) NOT NULL,
    CONSTRAINT analyst_tenant_access_pk PRIMARY KEY (role_name, tenant_id) NOT ENFORCED
);
