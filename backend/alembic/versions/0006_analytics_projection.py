"""Versioned event projection and evidence-backed risk findings.

Revision ID: 0006
Revises: 0005
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("audit_events", sa.Column("system_actor", sa.String(32)))
    op.drop_constraint("ck_audit_identity", "audit_events", type_="check")
    op.create_check_constraint("ck_audit_identity", "audit_events",
                               "(system_actor IS NULL AND (actor_id IS NOT NULL OR agent_id IS NOT NULL)) OR "
                               "(system_actor IS NOT NULL AND system_actor = 'risk-engine' AND actor_id IS NULL AND agent_id IS NULL)")
    op.create_table(
        "analytics_events",
        sa.Column("tenant_id", sa.String(63), nullable=False),
        sa.Column("event_id", sa.Uuid(), nullable=False),
        sa.Column("schema_version", sa.SmallInteger(), nullable=False),
        sa.Column("event_timestamp", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("payload_hash", sa.String(64), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "event_id"),
        sa.ForeignKeyConstraint(["tenant_id", "event_id"], ["audit_events.tenant_id", "audit_events.id"]),
    )
    op.create_index("ix_analytics_event_time", "analytics_events", ["tenant_id", "event_timestamp", "event_id"])
    op.create_table(
        "risk_findings",
        sa.Column("tenant_id", sa.String(63), nullable=False),
        sa.Column("finding_id", sa.Uuid(), nullable=False),
        sa.Column("anchor_event_id", sa.Uuid(), nullable=False),
        sa.Column("incident_id", sa.Uuid(), nullable=False),
        sa.Column("rule_id", sa.String(2), nullable=False),
        sa.Column("rule_version", sa.SmallInteger(), nullable=False),
        sa.Column("severity", sa.String(8), nullable=False),
        sa.Column("risk_score", sa.SmallInteger(), nullable=False),
        sa.Column("event_timestamp", sa.DateTime(timezone=True), nullable=False),
        sa.Column("detected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("vendor_id", sa.Uuid()),
        sa.Column("invoice_id", sa.Uuid()),
        sa.Column("payment_id", sa.Uuid()),
        sa.Column("details", JSONB(), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "finding_id"),
        sa.ForeignKeyConstraint(["tenant_id", "anchor_event_id"], ["audit_events.tenant_id", "audit_events.id"]),
        sa.ForeignKeyConstraint(["tenant_id", "incident_id"], ["incidents.tenant_id", "incidents.incident_id"]),
        sa.CheckConstraint("risk_score BETWEEN 0 AND 100", name="ck_risk_finding_score"),
        sa.CheckConstraint("severity IN ('LOW','MEDIUM','HIGH','CRITICAL')", name="ck_risk_finding_severity"),
    )
    op.create_index("ix_risk_finding_detected", "risk_findings", ["tenant_id", "detected_at", "finding_id"])
    op.create_index("ix_risk_finding_incident", "risk_findings", ["tenant_id", "incident_id"])


def downgrade() -> None:
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM audit_events WHERE system_actor IS NOT NULL)
        OR EXISTS (SELECT 1 FROM analytics_events) OR EXISTS (SELECT 1 FROM risk_findings) THEN
        RAISE EXCEPTION 'Cannot downgrade while analytics history exists'; END IF; END $$""")
    op.drop_table("risk_findings")
    op.drop_table("analytics_events")
    op.drop_constraint("ck_audit_identity", "audit_events", type_="check")
    op.create_check_constraint("ck_audit_identity", "audit_events", "actor_id IS NOT NULL OR agent_id IS NOT NULL")
    op.drop_column("audit_events", "system_actor")
