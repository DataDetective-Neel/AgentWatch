"""Attribute execution to the trusted payment worker.

Revision ID: 0008
Revises: 0007
"""

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

HUMAN_OR_AGENT = "(system_actor IS NULL AND (actor_id IS NOT NULL OR agent_id IS NOT NULL))"
RISK_ENGINE = "(system_actor = 'risk-engine' AND agent_id IS NULL)"
PAYMENT_WORKER = ("(system_actor = 'payment-worker' AND agent_id IS NOT NULL "
                  "AND action IN ('PAYMENT_CLAIM', 'PAYMENT_SIMULATE'))")


def upgrade() -> None:
    op.drop_constraint("ck_audit_identity", "audit_events", type_="check")
    op.create_check_constraint("ck_audit_identity", "audit_events", f"""
        {HUMAN_OR_AGENT} OR (system_actor IS NOT NULL AND actor_id IS NULL AND ({RISK_ENGINE} OR {PAYMENT_WORKER}))
    """)


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM audit_events WHERE system_actor = 'payment-worker') THEN
            RAISE EXCEPTION 'Cannot downgrade while payment worker audit events exist';
        END IF;
    END $$""")
    op.drop_constraint("ck_audit_identity", "audit_events", type_="check")
    op.create_check_constraint("ck_audit_identity", "audit_events", f"""
        {HUMAN_OR_AGENT} OR (system_actor IS NOT NULL AND actor_id IS NULL AND {RISK_ENGINE})
    """)
