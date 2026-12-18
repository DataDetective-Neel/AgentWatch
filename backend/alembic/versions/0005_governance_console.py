"""Governance console incidents and audit read indexes.

Revision ID: 0005
Revises: 0004
"""

from alembic import op
import sqlalchemy as sa

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

AUDIT_INDEXES = {
    "ix_audit_tenant_trace": ["tenant_id", "trace_id", "occurred_at", "id"],
    "ix_audit_tenant_agent_time": ["tenant_id", "agent_id", "occurred_at"],
    "ix_audit_tenant_actor_time": ["tenant_id", "actor_id", "occurred_at"],
    "ix_audit_tenant_policy_time": ["tenant_id", "policy_version_id", "occurred_at"],
    **{f"ix_audit_tenant_subject_{name}": ["tenant_id", sa.text(f"(details['result']->>'{name}_id')")]
       for name in ("vendor", "invoice", "payment", "case", "incident", "entity", "po", "receipt")},
}


def upgrade() -> None:
    for name, columns in AUDIT_INDEXES.items():
        op.create_index(name, "audit_events", columns)
    op.create_table(
        "incidents",
        sa.Column("tenant_id", sa.String(63), nullable=False),
        sa.Column("incident_id", sa.Uuid(), nullable=False),
        sa.Column("source_event_id", sa.Uuid(), nullable=False),
        sa.Column("entity_type", sa.String(16)),
        sa.Column("entity_id", sa.Uuid()),
        sa.Column("agent_id", sa.String(63)),
        sa.Column("severity", sa.String(8), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("assigned_reviewer_id", sa.String(63)),
        sa.Column("resolution_notes", sa.String(500)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "incident_id"),
        sa.ForeignKeyConstraint(["tenant_id", "source_event_id"], ["audit_events.tenant_id", "audit_events.id"]),
        sa.ForeignKeyConstraint(["tenant_id", "agent_id"], ["agent_identities.tenant_id", "agent_identities.id"]),
        sa.ForeignKeyConstraint(["tenant_id", "assigned_reviewer_id"], ["users.tenant_id", "users.id"]),
        sa.UniqueConstraint("tenant_id", "source_event_id", name="uq_incident_source"),
        sa.CheckConstraint("status IN ('OPEN', 'INVESTIGATING', 'AWAITING_EVIDENCE', 'RESOLVED', 'CLOSED')",
                           name="ck_incident_status"),
        sa.CheckConstraint("severity IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')", name="ck_incident_severity"),
        sa.CheckConstraint("(entity_type IS NULL) = (entity_id IS NULL)", name="ck_incident_subject"),
    )
    op.create_index("ix_incident_tenant_created", "incidents", ["tenant_id", "created_at", "incident_id"])
    op.create_index("ix_incident_tenant_status", "incidents", ["tenant_id", "status", "created_at"])


def downgrade() -> None:
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM incidents) THEN
        RAISE EXCEPTION 'Cannot downgrade while investigation records exist'; END IF; END $$""")
    op.drop_table("incidents")
    for name in AUDIT_INDEXES:
        op.drop_index(name, table_name="audit_events")
