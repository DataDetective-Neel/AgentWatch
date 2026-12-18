"""Independent delivery state for the local projection and Snowflake.

Revision ID: 0007
Revises: 0006
"""

from alembic import op
import sqlalchemy as sa

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "analytics_deliveries",
        sa.Column("event_id", sa.Uuid(), nullable=False),
        sa.Column("target", sa.String(9), nullable=False),
        sa.Column("tenant_id", sa.String(63), nullable=False),
        sa.Column("status", sa.String(8), server_default="queued", nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.Column("lease_id", sa.Uuid()),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("retries", sa.Integer(), server_default="0", nullable=False),
        sa.Column("failures", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_error", sa.String(64)),
        sa.Column("last_result_at", sa.DateTime(timezone=True)),
        sa.Column("accepted_at", sa.DateTime(timezone=True)),
        sa.Column("duplicate_suppressed", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.PrimaryKeyConstraint("event_id", "target"),
        sa.ForeignKeyConstraint(["event_id"], ["outbox_events.event_id"]),
        sa.CheckConstraint("target IN ('local', 'snowflake')", name="ck_analytics_delivery_target"),
        sa.CheckConstraint("status IN ('queued', 'accepted', 'dead')", name="ck_analytics_delivery_status"),
        sa.CheckConstraint("status = 'queued' OR lease_id IS NULL", name="ck_analytics_delivery_lease"),
        sa.CheckConstraint("(status = 'accepted') = (accepted_at IS NOT NULL)", name="ck_analytics_delivery_acceptance"),
    )
    op.create_index("ix_analytics_delivery_ready", "analytics_deliveries", ["target", "available_at", "event_id"],
                    postgresql_where=sa.text("status = 'queued'"))
    op.create_index("ix_analytics_delivery_lease", "analytics_deliveries", ["target", "lease_id"],
                    postgresql_where=sa.text("lease_id IS NOT NULL"))
    op.create_index("ix_analytics_delivery_tenant_attempt", "analytics_deliveries",
                    ["tenant_id", "target", "last_result_at"])


def downgrade() -> None:
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM analytics_deliveries) THEN
        RAISE EXCEPTION 'Cannot downgrade while analytics delivery history exists'; END IF; END $$""")
    op.drop_table("analytics_deliveries")
