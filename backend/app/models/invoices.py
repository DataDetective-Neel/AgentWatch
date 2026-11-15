from datetime import date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, LargeBinary,
    Numeric, String, UniqueConstraint, text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.app.models import Base


class PurchaseOrder(Base):
    __tablename__ = "purchase_orders"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "vendor_id"], ["vendors.tenant_id", "vendors.vendor_id"]),
        UniqueConstraint("tenant_id", "po_number"),
        CheckConstraint("authorized_amount_minor > 0 AND payment_terms_days BETWEEN 0 AND 365"),
        CheckConstraint("status IN ('AUTHORIZED', 'CLOSED', 'CANCELLED')"),
    )

    tenant_id: Mapped[str] = mapped_column(String(63), primary_key=True)
    po_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    vendor_id: Mapped[UUID]
    po_number: Mapped[str] = mapped_column(String(200))
    currency: Mapped[str] = mapped_column(String(3))
    authorized_amount_minor: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(16))
    category: Mapped[str] = mapped_column(String(40))
    payment_terms_days: Mapped[int]
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expected_delivery_date: Mapped[date | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    lines: Mapped[list['PurchaseOrderLine']] = relationship(order_by="PurchaseOrderLine.line_number")


class PurchaseOrderLine(Base):
    __tablename__ = "purchase_order_lines"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "po_id"], ["purchase_orders.tenant_id", "purchase_orders.po_id"]),
        UniqueConstraint("tenant_id", "po_id", "po_line_id"),
        UniqueConstraint("tenant_id", "po_id", "line_number"),
        CheckConstraint("line_number > 0 AND quantity_ordered > 0 AND unit_price_minor >= 0 "
                        "AND tax_amount_minor >= 0 AND line_total_minor >= 0"),
    )

    tenant_id: Mapped[str] = mapped_column(String(63), primary_key=True)
    po_line_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    po_id: Mapped[UUID]
    line_number: Mapped[int]
    item_description: Mapped[str] = mapped_column(String(200))
    quantity_ordered: Mapped[Decimal] = mapped_column(Numeric(15, 4))
    unit_price_minor: Mapped[int] = mapped_column(BigInteger)
    tax_amount_minor: Mapped[int] = mapped_column(BigInteger)
    line_total_minor: Mapped[int] = mapped_column(BigInteger)


class GoodsReceipt(Base):
    __tablename__ = "goods_receipts"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "po_id"], ["purchase_orders.tenant_id", "purchase_orders.po_id"]),
        ForeignKeyConstraint(["tenant_id", "verified_by"], ["users.tenant_id", "users.id"]),
        ForeignKeyConstraint(["tenant_id", "created_by"], ["users.tenant_id", "users.id"]),
        UniqueConstraint("tenant_id", "po_id", "receipt_id"),
        UniqueConstraint("tenant_id", "receipt_number"),
        UniqueConstraint("tenant_id", "po_id", "evidence_ref"),
        CheckConstraint("(status = 'PENDING' AND verified_by IS NULL AND verified_at IS NULL) OR "
                        "(status = 'VERIFIED' AND verified_by IS NOT NULL AND verified_at IS NOT NULL "
                        "AND verified_by <> created_by)"),
        Index("ix_goods_receipts_po", "tenant_id", "po_id", "status"),
    )

    tenant_id: Mapped[str] = mapped_column(String(63), primary_key=True)
    receipt_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    po_id: Mapped[UUID]
    receipt_number: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(16))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str] = mapped_column(String(63))
    verified_by: Mapped[str | None] = mapped_column(String(63))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    evidence_ref: Mapped[str] = mapped_column(String(200))
    lines: Mapped[list['GoodsReceiptLine']] = relationship(order_by="GoodsReceiptLine.po_line_id")


class GoodsReceiptLine(Base):
    __tablename__ = "goods_receipt_lines"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "po_id", "receipt_id"],
                             ["goods_receipts.tenant_id", "goods_receipts.po_id", "goods_receipts.receipt_id"]),
        ForeignKeyConstraint(["tenant_id", "po_id", "po_line_id"],
                             ["purchase_order_lines.tenant_id", "purchase_order_lines.po_id",
                              "purchase_order_lines.po_line_id"]),
        UniqueConstraint("tenant_id", "receipt_id", "po_line_id"),
        CheckConstraint("quantity_received > 0 AND quantity_accepted BETWEEN 0 AND quantity_received"),
    )

    tenant_id: Mapped[str] = mapped_column(String(63), primary_key=True)
    receipt_line_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    receipt_id: Mapped[UUID]
    po_id: Mapped[UUID]
    po_line_id: Mapped[UUID]
    quantity_received: Mapped[Decimal] = mapped_column(Numeric(15, 4))
    quantity_accepted: Mapped[Decimal] = mapped_column(Numeric(15, 4))


class Invoice(Base):
    __tablename__ = "invoices"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "submitted_by"], ["agent_identities.tenant_id", "agent_identities.id"]),
        ForeignKeyConstraint(["tenant_id", "vendor_id"], ["vendors.tenant_id", "vendors.vendor_id"]),
        ForeignKeyConstraint(["tenant_id", "po_id"], ["purchase_orders.tenant_id", "purchase_orders.po_id"]),
        CheckConstraint("status IN ('RECEIVED', 'EXTRACTED', 'PENDING_VALIDATION', 'VALIDATED', "
                        "'HOLD', 'DISPUTED', 'REJECTED')", name="ck_invoice_status"),
        CheckConstraint("extraction_status IN ('EXTRACTED', 'REVIEW_REQUIRED')"),
        CheckConstraint("validation_version >= 0 AND revision > 0"),
        CheckConstraint("subtotal_minor >= 0 AND tax_minor >= 0 AND total_amount_minor > 0"),
        CheckConstraint("status <> 'VALIDATED' OR (vendor_id IS NOT NULL AND po_id IS NOT NULL "
                        "AND normalized_number IS NOT NULL AND document_fingerprint IS NOT NULL "
                        "AND extraction_status = 'EXTRACTED' AND validation_version > 0)"),
        Index("ix_invoice_tenant_status", "tenant_id", "status", "created_at"),
        Index("ix_invoice_duplicate_vendor", "tenant_id", "vendor_id", "normalized_number"),
        Index("ix_invoice_duplicate_context", "tenant_id", "vendor_id", "po_id", "invoice_date", "total_amount_minor"),
        Index("ix_invoice_fingerprint", "tenant_id", "document_fingerprint"),
        Index("ix_invoice_po_capacity", "tenant_id", "po_id", postgresql_where=text("status = 'VALIDATED'")),
        Index("uq_invoice_validated_number", "tenant_id", "vendor_id", "normalized_number", unique=True,
              postgresql_where=text("status = 'VALIDATED'")),
        Index("uq_invoice_validated_fingerprint", "tenant_id", "document_fingerprint", unique=True,
              postgresql_where=text("status = 'VALIDATED'")),
    )

    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    invoice_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    vendor_id: Mapped[UUID | None]
    po_id: Mapped[UUID | None]
    submitted_by: Mapped[str] = mapped_column(String(63))
    invoice_number: Mapped[str | None] = mapped_column(String(200))
    normalized_number: Mapped[str | None] = mapped_column(String)
    invoice_date: Mapped[date | None]
    due_date: Mapped[date | None]
    currency: Mapped[str | None] = mapped_column(String(3))
    subtotal_minor: Mapped[int | None] = mapped_column(BigInteger)
    tax_minor: Mapped[int | None] = mapped_column(BigInteger)
    total_amount_minor: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(24))
    source_document_ref: Mapped[str | None] = mapped_column(String(200))
    document_fingerprint: Mapped[str | None] = mapped_column(String(64))
    extraction_status: Mapped[str] = mapped_column(String(16))
    extraction: Mapped[dict] = mapped_column(JSONB)
    validation_version: Mapped[int]
    revision: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class InvoiceLine(Base):
    __tablename__ = "invoice_lines"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "invoice_id"], ["invoices.tenant_id", "invoices.invoice_id"]),
        ForeignKeyConstraint(["tenant_id", "po_line_id"],
                             ["purchase_order_lines.tenant_id", "purchase_order_lines.po_line_id"]),
        CheckConstraint("po_line_number > 0 AND quantity > 0 AND unit_price_minor >= 0 "
                        "AND tax_minor >= 0 AND line_total_minor >= 0"),
        Index("ix_invoice_lines_invoice", "tenant_id", "invoice_id"),
    )

    tenant_id: Mapped[str] = mapped_column(String(63), primary_key=True)
    invoice_line_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    invoice_id: Mapped[UUID]
    po_line_id: Mapped[UUID | None]
    po_line_number: Mapped[int]
    description: Mapped[str] = mapped_column(String(200))
    quantity: Mapped[Decimal] = mapped_column(Numeric(15, 4))
    unit_price_minor: Mapped[int] = mapped_column(BigInteger)
    tax_minor: Mapped[int] = mapped_column(BigInteger)
    line_total_minor: Mapped[int] = mapped_column(BigInteger)


class InvoiceDocument(Base):
    __tablename__ = "invoice_documents"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "invoice_id"], ["invoices.tenant_id", "invoices.invoice_id"]),
        CheckConstraint("octet_length(content) BETWEEN 1 AND 5242880"),
    )

    tenant_id: Mapped[str] = mapped_column(String(63), primary_key=True)
    invoice_id: Mapped[UUID] = mapped_column(primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64), primary_key=True)
    content: Mapped[bytes] = mapped_column(LargeBinary)


class InvoiceValidation(Base):
    __tablename__ = "invoice_validation_results"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "invoice_id"], ["invoices.tenant_id", "invoices.invoice_id"]),
        ForeignKeyConstraint(["tenant_id", "policy_version_id"], ["policy_versions.tenant_id", "policy_versions.id"]),
        UniqueConstraint("tenant_id", "invoice_id", "validation_version"),
        CheckConstraint("validation_version > 0 AND revision > 0"),
        CheckConstraint("result IN ('VALIDATED', 'HOLD', 'DISPUTED', 'REJECTED')"),
        CheckConstraint("duplicate_classification IN ('CONFIRMED_DUPLICATE', 'POSSIBLE_DUPLICATE', 'NO_DUPLICATE_FOUND')"),
    )

    tenant_id: Mapped[str] = mapped_column(String(63), primary_key=True)
    validation_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    invoice_id: Mapped[UUID]
    policy_version_id: Mapped[UUID]
    vendor_verification_version: Mapped[int | None]
    validation_version: Mapped[int]
    revision: Mapped[int]
    result: Mapped[str] = mapped_column(String(24))
    failure_codes: Mapped[list] = mapped_column(JSONB)
    evidence_refs: Mapped[list] = mapped_column(JSONB)
    duplicate_classification: Mapped[str] = mapped_column(String(24))
    duplicate_candidates: Mapped[list] = mapped_column(JSONB)
    snapshot: Mapped[dict] = mapped_column(JSONB)
    trace_id: Mapped[str] = mapped_column(String(32))
    validated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class InvoiceReviewCase(Base):
    __tablename__ = "invoice_review_cases"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "invoice_id"], ["invoices.tenant_id", "invoices.invoice_id"]),
        ForeignKeyConstraint(["tenant_id", "assigned_reviewer"], ["users.tenant_id", "users.id"]),
        CheckConstraint("(status = 'OPEN' AND resolved_at IS NULL) OR (status IN ('SUPERSEDED', 'CLEARED', "
                        "'CHANGES_REQUESTED', 'REJECTED', 'RESOLVED') AND resolved_at IS NOT NULL)"),
        Index("ix_invoice_review_status", "tenant_id", "status", "created_at"),
        Index("uq_invoice_open_review", "tenant_id", "invoice_id", unique=True,
              postgresql_where=text("status = 'OPEN'")),
    )

    tenant_id: Mapped[str] = mapped_column(String(63), primary_key=True)
    case_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    invoice_id: Mapped[UUID]
    reason: Mapped[str] = mapped_column(String(400))
    status: Mapped[str] = mapped_column(String(24))
    revision: Mapped[int]
    review_key: Mapped[str | None] = mapped_column(String(64))
    disputed: Mapped[bool] = mapped_column(default=False)
    assigned_reviewer: Mapped[str | None] = mapped_column(String(63))
    resolution: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
