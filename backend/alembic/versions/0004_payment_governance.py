"""payment_governance

Revision ID: 0004
Revises: 0003
"""

from alembic import op
import sqlalchemy as sa


revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('vendor_bank_accounts', sa.Column(
        'bank_account_version', sa.Integer(), server_default=sa.text('1'), nullable=False))
    op.execute("""
        UPDATE vendor_bank_accounts AS bank SET bank_account_version = versions.version
        FROM (
            SELECT tenant_id, account_ref_id,
                   row_number() OVER (PARTITION BY tenant_id, vendor_id ORDER BY verified_at, account_ref_id) AS version
            FROM vendor_bank_accounts
        ) AS versions
        WHERE bank.tenant_id = versions.tenant_id AND bank.account_ref_id = versions.account_ref_id
    """)
    op.create_check_constraint('ck_bank_account_version', 'vendor_bank_accounts', 'bank_account_version > 0')
    op.create_unique_constraint('uq_bank_payment_binding', 'vendor_bank_accounts',
                                ['tenant_id', 'vendor_id', 'account_ref_id', 'bank_account_version'])
    op.create_unique_constraint('uq_bank_vendor_version', 'vendor_bank_accounts',
                                ['tenant_id', 'vendor_id', 'bank_account_version'])
    op.create_table('payment_department_scopes',
    sa.Column('tenant_id', sa.String(length=63), nullable=False),
    sa.Column('reviewer_id', sa.String(length=63), nullable=False),
    sa.Column('purchase_category', sa.String(length=40), nullable=False),
    sa.ForeignKeyConstraint(['tenant_id', 'reviewer_id'], ['users.tenant_id', 'users.id'], ),
    sa.PrimaryKeyConstraint('tenant_id', 'reviewer_id', 'purchase_category')
    )
    op.create_table('payment_requests',
    sa.Column('tenant_id', sa.String(length=63), nullable=False),
    sa.Column('payment_id', sa.Uuid(), nullable=False),
    sa.Column('invoice_id', sa.Uuid(), nullable=False),
    sa.Column('vendor_id', sa.Uuid(), nullable=False),
    sa.Column('account_ref_id', sa.Uuid(), nullable=False),
    sa.Column('bank_account_version', sa.Integer(), nullable=False),
    sa.Column('amount_minor', sa.BigInteger(), nullable=False),
    sa.Column('currency', sa.String(length=3), nullable=False),
    sa.Column('due_date', sa.Date(), nullable=False),
    sa.Column('policy_version_id', sa.Uuid(), nullable=False),
    sa.Column('idempotency_key', sa.String(length=128), nullable=False),
    sa.Column('status', sa.String(length=24), nullable=False),
    sa.Column('created_by_agent_id', sa.String(length=63), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('payment_version', sa.Integer(), nullable=False),
    sa.Column('invoice_validation_version', sa.Integer(), nullable=False),
    sa.Column('normalized_invoice_number', sa.String(), nullable=False),
    sa.Column('document_fingerprint', sa.String(length=64), nullable=False),
    sa.Column('purchase_category', sa.String(length=40), nullable=False),
    sa.CheckConstraint("status IN ('PROPOSED', 'PENDING_CHECKS', 'HOLD', 'PENDING_APPROVAL', 'APPROVED', 'SCHEDULED', 'EXECUTING', 'PAID', 'REJECTED', 'CANCELLED', 'RECONCILIATION_REQUIRED', 'FAILED')"),
    sa.CheckConstraint('amount_minor > 0 AND payment_version > 0 AND bank_account_version > 0'),
    sa.ForeignKeyConstraint(['tenant_id', 'created_by_agent_id'], ['agent_identities.tenant_id', 'agent_identities.id'], ),
    sa.ForeignKeyConstraint(['tenant_id', 'invoice_id', 'invoice_validation_version'], ['invoice_validation_results.tenant_id', 'invoice_validation_results.invoice_id', 'invoice_validation_results.validation_version'], ),
    sa.ForeignKeyConstraint(['tenant_id', 'invoice_id'], ['invoices.tenant_id', 'invoices.invoice_id'], ),
    sa.ForeignKeyConstraint(['tenant_id', 'policy_version_id'], ['policy_versions.tenant_id', 'policy_versions.id'], ),
    sa.ForeignKeyConstraint(['tenant_id', 'vendor_id', 'account_ref_id', 'bank_account_version'], ['vendor_bank_accounts.tenant_id', 'vendor_bank_accounts.vendor_id', 'vendor_bank_accounts.account_ref_id', 'vendor_bank_accounts.bank_account_version'], ),
    sa.ForeignKeyConstraint(['tenant_id', 'vendor_id'], ['vendors.tenant_id', 'vendors.vendor_id'], ),
    sa.PrimaryKeyConstraint('tenant_id', 'payment_id'),
    sa.UniqueConstraint('tenant_id', 'created_by_agent_id', 'idempotency_key'),
    sa.UniqueConstraint('tenant_id', 'document_fingerprint'),
    sa.UniqueConstraint('tenant_id', 'invoice_id'),
    sa.UniqueConstraint('tenant_id', 'vendor_id', 'normalized_invoice_number')
    )
    op.create_index('ix_payment_tenant_status', 'payment_requests', ['tenant_id', 'status', 'created_at'], unique=False)
    op.create_table('payment_approvals',
    sa.Column('tenant_id', sa.String(length=63), nullable=False),
    sa.Column('approval_id', sa.Uuid(), nullable=False),
    sa.Column('payment_id', sa.Uuid(), nullable=False),
    sa.Column('reviewer_id', sa.String(length=63), nullable=False),
    sa.Column('reviewer_role', sa.String(length=32), nullable=False),
    sa.Column('decision', sa.String(length=8), nullable=False),
    sa.Column('payment_version', sa.Integer(), nullable=False),
    sa.Column('policy_version_id', sa.Uuid(), nullable=False),
    sa.Column('amount_minor', sa.BigInteger(), nullable=False),
    sa.Column('currency', sa.String(length=3), nullable=False),
    sa.Column('account_ref_id', sa.Uuid(), nullable=False),
    sa.Column('bank_account_version', sa.Integer(), nullable=False),
    sa.Column('reason', sa.String(length=500), nullable=False),
    sa.Column('decided_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("decision IN ('APPROVE', 'REJECT')"),
    sa.CheckConstraint("reviewer_role IN ('DEPARTMENT_MANAGER', 'FINANCE_MANAGER', 'CFO')"),
    sa.CheckConstraint('amount_minor > 0 AND payment_version > 0 AND bank_account_version > 0'),
    sa.ForeignKeyConstraint(['tenant_id', 'account_ref_id'], ['vendor_bank_accounts.tenant_id', 'vendor_bank_accounts.account_ref_id'], ),
    sa.ForeignKeyConstraint(['tenant_id', 'payment_id'], ['payment_requests.tenant_id', 'payment_requests.payment_id'], ),
    sa.ForeignKeyConstraint(['tenant_id', 'policy_version_id'], ['policy_versions.tenant_id', 'policy_versions.id'], ),
    sa.ForeignKeyConstraint(['tenant_id', 'reviewer_id'], ['users.tenant_id', 'users.id'], ),
    sa.PrimaryKeyConstraint('tenant_id', 'approval_id'),
    sa.UniqueConstraint('tenant_id', 'payment_id', 'payment_version', 'reviewer_id')
    )
    op.create_table('payment_attempts',
    sa.Column('tenant_id', sa.String(length=63), nullable=False),
    sa.Column('attempt_id', sa.Uuid(), nullable=False),
    sa.Column('payment_id', sa.Uuid(), nullable=False),
    sa.Column('operation_key', sa.Uuid(), nullable=False),
    sa.Column('attempt_number', sa.Integer(), nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('claimed_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('executor_reference', sa.String(length=64), nullable=True),
    sa.Column('failure_reason', sa.String(length=500), nullable=True),
    sa.CheckConstraint("(status = 'CLAIMED') = (completed_at IS NULL)"),
    sa.CheckConstraint("status IN ('CLAIMED', 'BLOCKED', 'SUCCESS', 'DEFINITIVE_FAILURE', 'UNKNOWN')"),
    sa.CheckConstraint('attempt_number = 1'),
    sa.ForeignKeyConstraint(['tenant_id', 'payment_id'], ['payment_requests.tenant_id', 'payment_requests.payment_id'], ),
    sa.PrimaryKeyConstraint('tenant_id', 'attempt_id'),
    sa.UniqueConstraint('tenant_id', 'operation_key'),
    sa.UniqueConstraint('tenant_id', 'payment_id'),
    sa.UniqueConstraint('tenant_id', 'payment_id', 'attempt_id')
    )
    op.create_table('payment_schedule',
    sa.Column('tenant_id', sa.String(length=63), nullable=False),
    sa.Column('schedule_id', sa.Uuid(), nullable=False),
    sa.Column('payment_id', sa.Uuid(), nullable=False),
    sa.Column('scheduled_for', sa.DateTime(timezone=True), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('last_checked_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('next_check_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("(status IN ('SCHEDULED', 'CLAIMED')) = (next_check_at IS NOT NULL)"),
    sa.CheckConstraint("status IN ('SCHEDULED', 'CLAIMED', 'BLOCKED', 'CLOSED')"),
    sa.ForeignKeyConstraint(['tenant_id', 'payment_id'], ['payment_requests.tenant_id', 'payment_requests.payment_id'], ),
    sa.PrimaryKeyConstraint('tenant_id', 'schedule_id'),
    sa.UniqueConstraint('tenant_id', 'payment_id')
    )
    op.create_index('ix_payment_schedule_due', 'payment_schedule', ['next_check_at'], unique=False, postgresql_where=sa.text('next_check_at IS NOT NULL'))
    op.create_table('payment_reconciliation',
    sa.Column('tenant_id', sa.String(length=63), nullable=False),
    sa.Column('reconciliation_id', sa.Uuid(), nullable=False),
    sa.Column('payment_id', sa.Uuid(), nullable=False),
    sa.Column('attempt_id', sa.Uuid(), nullable=False),
    sa.Column('reconciliation_status', sa.String(length=16), nullable=False),
    sa.Column('observed_executor_status', sa.String(length=20), nullable=False),
    sa.Column('resolved_by', sa.String(length=63), nullable=True),
    sa.Column('resolution_reason', sa.String(length=500), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("(reconciliation_status = 'OPEN' AND resolved_at IS NULL AND resolved_by IS NULL) OR (reconciliation_status = 'RESOLVED' AND resolved_at IS NOT NULL AND resolved_by IS NOT NULL)"),
    sa.CheckConstraint("observed_executor_status IN ('UNKNOWN', 'SUCCESS', 'DEFINITIVE_FAILURE')"),
    sa.ForeignKeyConstraint(['tenant_id', 'payment_id', 'attempt_id'], ['payment_attempts.tenant_id', 'payment_attempts.payment_id', 'payment_attempts.attempt_id'], ),
    sa.ForeignKeyConstraint(['tenant_id', 'resolved_by'], ['users.tenant_id', 'users.id'], ),
    sa.PrimaryKeyConstraint('tenant_id', 'reconciliation_id'),
    sa.UniqueConstraint('tenant_id', 'payment_id')
    )
    op.create_table('simulated_payment_operations',
    sa.Column('tenant_id', sa.String(length=63), nullable=False),
    sa.Column('operation_key', sa.Uuid(), nullable=False),
    sa.Column('outcome', sa.String(length=20), nullable=False),
    sa.Column('executor_reference', sa.String(length=64), nullable=False),
    sa.Column('recorded_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('confirmation_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('confirmation_outcome', sa.String(length=20), nullable=True),
    sa.CheckConstraint("(confirmation_outcome IS NULL AND confirmation_at IS NULL) OR "
                       "(outcome = 'UNKNOWN' AND confirmation_at IS NOT NULL AND confirmation_outcome IS NOT NULL "
                       "AND confirmation_outcome IN ('SUCCESS', 'DEFINITIVE_FAILURE'))"),
    sa.CheckConstraint("outcome IN ('SUCCESS', 'DEFINITIVE_FAILURE', 'UNKNOWN')"),
    sa.ForeignKeyConstraint(['tenant_id', 'operation_key'], ['payment_attempts.tenant_id', 'payment_attempts.operation_key'], ),
    sa.PrimaryKeyConstraint('tenant_id', 'operation_key'),
    sa.UniqueConstraint('tenant_id', 'executor_reference')
    )


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM payment_requests) OR EXISTS (SELECT 1 FROM payment_department_scopes)
            THEN RAISE EXCEPTION 'Payment governance data exists. Revision 0004 cannot be downgraded.';
            END IF;
        END $$
    """)
    op.drop_table('simulated_payment_operations')
    op.drop_table('payment_reconciliation')
    op.drop_index('ix_payment_schedule_due', table_name='payment_schedule', postgresql_where=sa.text('next_check_at IS NOT NULL'))
    op.drop_table('payment_schedule')
    op.drop_table('payment_attempts')
    op.drop_table('payment_approvals')
    op.drop_index('ix_payment_tenant_status', table_name='payment_requests')
    op.drop_table('payment_requests')
    op.drop_table('payment_department_scopes')
    op.drop_constraint('uq_bank_payment_binding', 'vendor_bank_accounts', type_='unique')
    op.drop_constraint('uq_bank_vendor_version', 'vendor_bank_accounts', type_='unique')
    op.drop_constraint('ck_bank_account_version', 'vendor_bank_accounts', type_='check')
    op.drop_column('vendor_bank_accounts', 'bank_account_version')
