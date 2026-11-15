"""invoice_governance

Revision ID: 0003
Revises: 0002
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_index('uq_audit_idempotency', table_name='audit_events')
    op.create_index('uq_audit_idempotency', 'audit_events',
                    ['tenant_id', 'agent_id', 'action', 'idempotency_key'], unique=True,
                    postgresql_where=sa.text('idempotency_key IS NOT NULL AND actor_id IS NULL'))
    op.create_table('purchase_orders',
        sa.Column('tenant_id', sa.String(length=63), nullable=False),
        sa.Column('po_id', sa.Uuid(), nullable=False),
        sa.Column('vendor_id', sa.Uuid(), nullable=False),
        sa.Column('po_number', sa.String(length=200), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('authorized_amount_minor', sa.BigInteger(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('category', sa.String(length=40), nullable=False),
        sa.Column('payment_terms_days', sa.Integer(), nullable=False),
        sa.Column('issued_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expected_delivery_date', sa.Date(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('AUTHORIZED', 'CLOSED', 'CANCELLED')"),
        sa.CheckConstraint('authorized_amount_minor > 0 AND payment_terms_days BETWEEN 0 AND 365'),
        sa.ForeignKeyConstraint(['tenant_id', 'vendor_id'], ['vendors.tenant_id', 'vendors.vendor_id'], ),
        sa.PrimaryKeyConstraint('tenant_id', 'po_id'),
        sa.UniqueConstraint('tenant_id', 'po_number')
    )
    op.create_table('goods_receipts',
        sa.Column('tenant_id', sa.String(length=63), nullable=False),
        sa.Column('receipt_id', sa.Uuid(), nullable=False),
        sa.Column('po_id', sa.Uuid(), nullable=False),
        sa.Column('receipt_number', sa.String(length=200), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('received_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_by', sa.String(length=63), nullable=False),
        sa.Column('verified_by', sa.String(length=63), nullable=True),
        sa.Column('verified_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('evidence_ref', sa.String(length=200), nullable=False),
        sa.CheckConstraint("(status = 'PENDING' AND verified_by IS NULL AND verified_at IS NULL) OR (status = 'VERIFIED' AND verified_by IS NOT NULL AND verified_at IS NOT NULL AND verified_by <> created_by)"),
        sa.ForeignKeyConstraint(['tenant_id', 'created_by'], ['users.tenant_id', 'users.id'], ),
        sa.ForeignKeyConstraint(['tenant_id', 'po_id'], ['purchase_orders.tenant_id', 'purchase_orders.po_id'], ),
        sa.ForeignKeyConstraint(['tenant_id', 'verified_by'], ['users.tenant_id', 'users.id'], ),
        sa.PrimaryKeyConstraint('tenant_id', 'receipt_id'),
        sa.UniqueConstraint('tenant_id', 'po_id', 'receipt_id'),
        sa.UniqueConstraint('tenant_id', 'receipt_number'),
        sa.UniqueConstraint('tenant_id', 'po_id', 'evidence_ref')
    )
    op.create_index('ix_goods_receipts_po', 'goods_receipts', ['tenant_id', 'po_id', 'status'], unique=False)
    op.create_table('invoices',
        sa.Column('tenant_id', sa.String(length=63), nullable=False),
        sa.Column('invoice_id', sa.Uuid(), nullable=False),
        sa.Column('vendor_id', sa.Uuid(), nullable=True),
        sa.Column('po_id', sa.Uuid(), nullable=True),
        sa.Column('submitted_by', sa.String(length=63), nullable=False),
        sa.Column('invoice_number', sa.String(length=200), nullable=True),
        sa.Column('normalized_number', sa.String(), nullable=True),
        sa.Column('invoice_date', sa.Date(), nullable=True),
        sa.Column('due_date', sa.Date(), nullable=True),
        sa.Column('currency', sa.String(length=3), nullable=True),
        sa.Column('subtotal_minor', sa.BigInteger(), nullable=True),
        sa.Column('tax_minor', sa.BigInteger(), nullable=True),
        sa.Column('total_amount_minor', sa.BigInteger(), nullable=True),
        sa.Column('status', sa.String(length=24), nullable=False),
        sa.Column('source_document_ref', sa.String(length=200), nullable=True),
        sa.Column('document_fingerprint', sa.String(length=64), nullable=True),
        sa.Column('extraction_status', sa.String(length=16), nullable=False),
        sa.Column('extraction', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('validation_version', sa.Integer(), nullable=False),
        sa.Column('revision', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("extraction_status IN ('EXTRACTED', 'REVIEW_REQUIRED')"),
        sa.CheckConstraint("status <> 'VALIDATED' OR (vendor_id IS NOT NULL AND po_id IS NOT NULL AND normalized_number IS NOT NULL AND document_fingerprint IS NOT NULL AND extraction_status = 'EXTRACTED' AND validation_version > 0)"),
        sa.CheckConstraint("status IN ('RECEIVED', 'EXTRACTED', 'PENDING_VALIDATION', 'VALIDATED', 'HOLD', 'DISPUTED', 'REJECTED')", name='ck_invoice_status'),
        sa.CheckConstraint('subtotal_minor >= 0 AND tax_minor >= 0 AND total_amount_minor > 0'),
        sa.CheckConstraint('validation_version >= 0 AND revision > 0'),
        sa.ForeignKeyConstraint(['tenant_id', 'po_id'], ['purchase_orders.tenant_id', 'purchase_orders.po_id'], ),
        sa.ForeignKeyConstraint(['tenant_id', 'submitted_by'], ['agent_identities.tenant_id', 'agent_identities.id'], ),
        sa.ForeignKeyConstraint(['tenant_id', 'vendor_id'], ['vendors.tenant_id', 'vendors.vendor_id'], ),
        sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ),
        sa.PrimaryKeyConstraint('tenant_id', 'invoice_id')
    )
    op.create_index('ix_invoice_duplicate_context', 'invoices', ['tenant_id', 'vendor_id', 'po_id', 'invoice_date', 'total_amount_minor'], unique=False)
    op.create_index('ix_invoice_duplicate_vendor', 'invoices', ['tenant_id', 'vendor_id', 'normalized_number'], unique=False)
    op.create_index('ix_invoice_fingerprint', 'invoices', ['tenant_id', 'document_fingerprint'], unique=False)
    op.create_index('ix_invoice_po_capacity', 'invoices', ['tenant_id', 'po_id'], unique=False, postgresql_where=sa.text("status = 'VALIDATED'"))
    op.create_index('ix_invoice_tenant_status', 'invoices', ['tenant_id', 'status', 'created_at'], unique=False)
    op.create_index('uq_invoice_validated_fingerprint', 'invoices', ['tenant_id', 'document_fingerprint'], unique=True, postgresql_where=sa.text("status = 'VALIDATED'"))
    op.create_index('uq_invoice_validated_number', 'invoices', ['tenant_id', 'vendor_id', 'normalized_number'], unique=True, postgresql_where=sa.text("status = 'VALIDATED'"))
    op.create_table('purchase_order_lines',
        sa.Column('tenant_id', sa.String(length=63), nullable=False),
        sa.Column('po_line_id', sa.Uuid(), nullable=False),
        sa.Column('po_id', sa.Uuid(), nullable=False),
        sa.Column('line_number', sa.Integer(), nullable=False),
        sa.Column('item_description', sa.String(length=200), nullable=False),
        sa.Column('quantity_ordered', sa.Numeric(precision=15, scale=4), nullable=False),
        sa.Column('unit_price_minor', sa.BigInteger(), nullable=False),
        sa.Column('tax_amount_minor', sa.BigInteger(), nullable=False),
        sa.Column('line_total_minor', sa.BigInteger(), nullable=False),
        sa.CheckConstraint('line_number > 0 AND quantity_ordered > 0 AND unit_price_minor >= 0 AND tax_amount_minor >= 0 AND line_total_minor >= 0'),
        sa.ForeignKeyConstraint(['tenant_id', 'po_id'], ['purchase_orders.tenant_id', 'purchase_orders.po_id'], ),
        sa.PrimaryKeyConstraint('tenant_id', 'po_line_id'),
        sa.UniqueConstraint('tenant_id', 'po_id', 'line_number'),
        sa.UniqueConstraint('tenant_id', 'po_id', 'po_line_id')
    )
    op.create_table('goods_receipt_lines',
        sa.Column('tenant_id', sa.String(length=63), nullable=False),
        sa.Column('receipt_line_id', sa.Uuid(), nullable=False),
        sa.Column('receipt_id', sa.Uuid(), nullable=False),
        sa.Column('po_id', sa.Uuid(), nullable=False),
        sa.Column('po_line_id', sa.Uuid(), nullable=False),
        sa.Column('quantity_received', sa.Numeric(precision=15, scale=4), nullable=False),
        sa.Column('quantity_accepted', sa.Numeric(precision=15, scale=4), nullable=False),
        sa.CheckConstraint('quantity_received > 0 AND quantity_accepted BETWEEN 0 AND quantity_received'),
        sa.ForeignKeyConstraint(['tenant_id', 'po_id', 'po_line_id'], ['purchase_order_lines.tenant_id', 'purchase_order_lines.po_id', 'purchase_order_lines.po_line_id'], ),
        sa.ForeignKeyConstraint(['tenant_id', 'po_id', 'receipt_id'], ['goods_receipts.tenant_id', 'goods_receipts.po_id', 'goods_receipts.receipt_id'], ),
        sa.PrimaryKeyConstraint('tenant_id', 'receipt_line_id'),
        sa.UniqueConstraint('tenant_id', 'receipt_id', 'po_line_id')
    )
    op.create_table('invoice_documents',
        sa.Column('tenant_id', sa.String(length=63), nullable=False),
        sa.Column('invoice_id', sa.Uuid(), nullable=False),
        sa.Column('fingerprint', sa.String(length=64), nullable=False),
        sa.Column('content', sa.LargeBinary(), nullable=False),
        sa.CheckConstraint('octet_length(content) BETWEEN 1 AND 5242880'),
        sa.ForeignKeyConstraint(['tenant_id', 'invoice_id'], ['invoices.tenant_id', 'invoices.invoice_id'], ),
        sa.PrimaryKeyConstraint('tenant_id', 'invoice_id', 'fingerprint')
    )
    op.create_table('invoice_lines',
        sa.Column('tenant_id', sa.String(length=63), nullable=False),
        sa.Column('invoice_line_id', sa.Uuid(), nullable=False),
        sa.Column('invoice_id', sa.Uuid(), nullable=False),
        sa.Column('po_line_id', sa.Uuid(), nullable=True),
        sa.Column('po_line_number', sa.Integer(), nullable=False),
        sa.Column('description', sa.String(length=200), nullable=False),
        sa.Column('quantity', sa.Numeric(precision=15, scale=4), nullable=False),
        sa.Column('unit_price_minor', sa.BigInteger(), nullable=False),
        sa.Column('tax_minor', sa.BigInteger(), nullable=False),
        sa.Column('line_total_minor', sa.BigInteger(), nullable=False),
        sa.CheckConstraint('po_line_number > 0 AND quantity > 0 AND unit_price_minor >= 0 AND tax_minor >= 0 AND line_total_minor >= 0'),
        sa.ForeignKeyConstraint(['tenant_id', 'invoice_id'], ['invoices.tenant_id', 'invoices.invoice_id'], ),
        sa.ForeignKeyConstraint(['tenant_id', 'po_line_id'], ['purchase_order_lines.tenant_id', 'purchase_order_lines.po_line_id'], ),
        sa.PrimaryKeyConstraint('tenant_id', 'invoice_line_id')
    )
    op.create_index('ix_invoice_lines_invoice', 'invoice_lines', ['tenant_id', 'invoice_id'], unique=False)
    op.create_table('invoice_review_cases',
        sa.Column('tenant_id', sa.String(length=63), nullable=False),
        sa.Column('case_id', sa.Uuid(), nullable=False),
        sa.Column('invoice_id', sa.Uuid(), nullable=False),
        sa.Column('reason', sa.String(length=400), nullable=False),
        sa.Column('status', sa.String(length=24), nullable=False),
        sa.Column('revision', sa.Integer(), nullable=False),
        sa.Column('review_key', sa.String(length=64), nullable=True),
        sa.Column('disputed', sa.Boolean(), nullable=False),
        sa.Column('assigned_reviewer', sa.String(length=63), nullable=True),
        sa.Column('resolution', sa.String(length=500), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("(status = 'OPEN' AND resolved_at IS NULL) OR (status IN ('SUPERSEDED', 'CLEARED', 'CHANGES_REQUESTED', 'REJECTED', 'RESOLVED') AND resolved_at IS NOT NULL)"),
        sa.ForeignKeyConstraint(['tenant_id', 'assigned_reviewer'], ['users.tenant_id', 'users.id'], ),
        sa.ForeignKeyConstraint(['tenant_id', 'invoice_id'], ['invoices.tenant_id', 'invoices.invoice_id'], ),
        sa.PrimaryKeyConstraint('tenant_id', 'case_id')
    )
    op.create_index('ix_invoice_review_status', 'invoice_review_cases', ['tenant_id', 'status', 'created_at'], unique=False)
    op.create_index('uq_invoice_open_review', 'invoice_review_cases', ['tenant_id', 'invoice_id'], unique=True, postgresql_where=sa.text("status = 'OPEN'"))
    op.create_table('invoice_validation_results',
        sa.Column('tenant_id', sa.String(length=63), nullable=False),
        sa.Column('validation_id', sa.Uuid(), nullable=False),
        sa.Column('invoice_id', sa.Uuid(), nullable=False),
        sa.Column('policy_version_id', sa.Uuid(), nullable=False),
        sa.Column('vendor_verification_version', sa.Integer(), nullable=True),
        sa.Column('validation_version', sa.Integer(), nullable=False),
        sa.Column('revision', sa.Integer(), nullable=False),
        sa.Column('result', sa.String(length=24), nullable=False),
        sa.Column('failure_codes', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('evidence_refs', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('duplicate_classification', sa.String(length=24), nullable=False),
        sa.Column('duplicate_candidates', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('snapshot', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('trace_id', sa.String(length=32), nullable=False),
        sa.Column('validated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("duplicate_classification IN ('CONFIRMED_DUPLICATE', 'POSSIBLE_DUPLICATE', 'NO_DUPLICATE_FOUND')"),
        sa.CheckConstraint("result IN ('VALIDATED', 'HOLD', 'DISPUTED', 'REJECTED')"),
        sa.CheckConstraint('validation_version > 0 AND revision > 0'),
        sa.ForeignKeyConstraint(['tenant_id', 'invoice_id'], ['invoices.tenant_id', 'invoices.invoice_id'], ),
        sa.ForeignKeyConstraint(['tenant_id', 'policy_version_id'], ['policy_versions.tenant_id', 'policy_versions.id'], ),
        sa.PrimaryKeyConstraint('tenant_id', 'validation_id'),
        sa.UniqueConstraint('tenant_id', 'invoice_id', 'validation_version')
    )
    op.create_index('uq_audit_human_idempotency', 'audit_events', ['tenant_id', 'actor_id', 'action', 'idempotency_key'], unique=True, postgresql_where=sa.text('idempotency_key IS NOT NULL AND actor_id IS NOT NULL'))


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM purchase_orders)
                OR EXISTS (SELECT 1 FROM invoices)
                OR EXISTS (SELECT 1 FROM policies WHERE policy_type = 'invoice')
            THEN RAISE EXCEPTION 'Invoice governance data exists. Revision 0003 cannot be downgraded.';
            END IF;
        END $$
    """)
    op.drop_index('uq_audit_human_idempotency', table_name='audit_events', postgresql_where=sa.text('idempotency_key IS NOT NULL AND actor_id IS NOT NULL'))
    op.drop_index('uq_audit_idempotency', table_name='audit_events')
    op.create_index('uq_audit_idempotency', 'audit_events',
                    ['tenant_id', 'agent_id', 'action', 'idempotency_key'], unique=True,
                    postgresql_where=sa.text('idempotency_key IS NOT NULL'))
    op.drop_table('invoice_validation_results')
    op.drop_index('uq_invoice_open_review', table_name='invoice_review_cases', postgresql_where=sa.text("status = 'OPEN'"))
    op.drop_index('ix_invoice_review_status', table_name='invoice_review_cases')
    op.drop_table('invoice_review_cases')
    op.drop_index('ix_invoice_lines_invoice', table_name='invoice_lines')
    op.drop_table('invoice_lines')
    op.drop_table('invoice_documents')
    op.drop_table('goods_receipt_lines')
    op.drop_table('purchase_order_lines')
    op.drop_index('uq_invoice_validated_number', table_name='invoices', postgresql_where=sa.text("status = 'VALIDATED'"))
    op.drop_index('uq_invoice_validated_fingerprint', table_name='invoices', postgresql_where=sa.text("status = 'VALIDATED'"))
    op.drop_index('ix_invoice_tenant_status', table_name='invoices')
    op.drop_index('ix_invoice_po_capacity', table_name='invoices', postgresql_where=sa.text("status = 'VALIDATED'"))
    op.drop_index('ix_invoice_fingerprint', table_name='invoices')
    op.drop_index('ix_invoice_duplicate_vendor', table_name='invoices')
    op.drop_index('ix_invoice_duplicate_context', table_name='invoices')
    op.drop_table('invoices')
    op.drop_index('ix_goods_receipts_po', table_name='goods_receipts')
    op.drop_table('goods_receipts')
    op.drop_table('purchase_orders')
