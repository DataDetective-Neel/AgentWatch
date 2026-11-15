from datetime import date, datetime
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKeyConstraint, Index, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.models import Base


class DepartmentApprovalScope(Base):
    __tablename__ = "payment_department_scopes"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "reviewer_id"], ["users.tenant_id", "users.id"]),
    )

    tenant_id: Mapped[str] = mapped_column(String(63), primary_key=True)
    reviewer_id: Mapped[str] = mapped_column(String(63), primary_key=True)
    purchase_category: Mapped[str] = mapped_column(String(40), primary_key=True)


class PaymentRequest(Base):
    __tablename__ = "payment_requests"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "invoice_id"], ["invoices.tenant_id", "invoices.invoice_id"]),
        ForeignKeyConstraint(["tenant_id", "vendor_id"], ["vendors.tenant_id", "vendors.vendor_id"]),
        ForeignKeyConstraint(["tenant_id", "vendor_id", "account_ref_id", "bank_account_version"],
                             ["vendor_bank_accounts.tenant_id", "vendor_bank_accounts.vendor_id",
                              "vendor_bank_accounts.account_ref_id", "vendor_bank_accounts.bank_account_version"]),
        ForeignKeyConstraint(["tenant_id", "policy_version_id"], ["policy_versions.tenant_id", "policy_versions.id"]),
        ForeignKeyConstraint(["tenant_id", "created_by_agent_id"], ["agent_identities.tenant_id", "agent_identities.id"]),
        ForeignKeyConstraint(["tenant_id", "invoice_id", "invoice_validation_version"],
                             ["invoice_validation_results.tenant_id", "invoice_validation_results.invoice_id",
                              "invoice_validation_results.validation_version"]),
        UniqueConstraint("tenant_id", "invoice_id"),
        UniqueConstraint("tenant_id", "vendor_id", "normalized_invoice_number"),
        UniqueConstraint("tenant_id", "document_fingerprint"),
        UniqueConstraint("tenant_id", "created_by_agent_id", "idempotency_key"),
        CheckConstraint("amount_minor > 0 AND payment_version > 0 AND bank_account_version > 0"),
        CheckConstraint("status IN ('PROPOSED', 'PENDING_CHECKS', 'HOLD', 'PENDING_APPROVAL', 'APPROVED', "
                        "'SCHEDULED', 'EXECUTING', 'PAID', 'REJECTED', 'CANCELLED', 'RECONCILIATION_REQUIRED', 'FAILED')"),
        Index("ix_payment_tenant_status", "tenant_id", "status", "created_at"),
    )

    tenant_id: Mapped[str] = mapped_column(String(63), primary_key=True)
    payment_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    invoice_id: Mapped[UUID]
    vendor_id: Mapped[UUID]
    account_ref_id: Mapped[UUID]
    bank_account_version: Mapped[int]
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    due_date: Mapped[date]
    policy_version_id: Mapped[UUID]
    idempotency_key: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(24))
    created_by_agent_id: Mapped[str] = mapped_column(String(63))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    payment_version: Mapped[int]
    invoice_validation_version: Mapped[int]
    normalized_invoice_number: Mapped[str] = mapped_column(String)
    document_fingerprint: Mapped[str] = mapped_column(String(64))
    purchase_category: Mapped[str] = mapped_column(String(40))


class PaymentApproval(Base):
    __tablename__ = "payment_approvals"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "payment_id"], ["payment_requests.tenant_id", "payment_requests.payment_id"]),
        ForeignKeyConstraint(["tenant_id", "reviewer_id"], ["users.tenant_id", "users.id"]),
        ForeignKeyConstraint(["tenant_id", "policy_version_id"], ["policy_versions.tenant_id", "policy_versions.id"]),
        ForeignKeyConstraint(["tenant_id", "account_ref_id"],
                             ["vendor_bank_accounts.tenant_id", "vendor_bank_accounts.account_ref_id"]),
        UniqueConstraint("tenant_id", "payment_id", "payment_version", "reviewer_id"),
        CheckConstraint("reviewer_role IN ('DEPARTMENT_MANAGER', 'FINANCE_MANAGER', 'CFO')"),
        CheckConstraint("decision IN ('APPROVE', 'REJECT')"),
        CheckConstraint("amount_minor > 0 AND payment_version > 0 AND bank_account_version > 0"),
    )

    tenant_id: Mapped[str] = mapped_column(String(63), primary_key=True)
    approval_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    payment_id: Mapped[UUID]
    reviewer_id: Mapped[str] = mapped_column(String(63))
    reviewer_role: Mapped[str] = mapped_column(String(32))
    decision: Mapped[str] = mapped_column(String(8))
    payment_version: Mapped[int]
    policy_version_id: Mapped[UUID]
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    account_ref_id: Mapped[UUID]
    bank_account_version: Mapped[int]
    reason: Mapped[str] = mapped_column(String(500))
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PaymentAttempt(Base):
    __tablename__ = "payment_attempts"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "payment_id"], ["payment_requests.tenant_id", "payment_requests.payment_id"]),
        UniqueConstraint("tenant_id", "payment_id"),
        UniqueConstraint("tenant_id", "payment_id", "attempt_id"),
        UniqueConstraint("tenant_id", "operation_key"),
        CheckConstraint("attempt_number = 1"),
        CheckConstraint("status IN ('CLAIMED', 'BLOCKED', 'SUCCESS', 'DEFINITIVE_FAILURE', 'UNKNOWN')"),
        CheckConstraint("(status = 'CLAIMED') = (completed_at IS NULL)"),
    )

    tenant_id: Mapped[str] = mapped_column(String(63), primary_key=True)
    attempt_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    payment_id: Mapped[UUID]
    operation_key: Mapped[UUID]
    attempt_number: Mapped[int]
    status: Mapped[str] = mapped_column(String(20))
    claimed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    executor_reference: Mapped[str | None] = mapped_column(String(64))
    failure_reason: Mapped[str | None] = mapped_column(String(500))


class PaymentReconciliation(Base):
    __tablename__ = "payment_reconciliation"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "payment_id", "attempt_id"],
                             ["payment_attempts.tenant_id", "payment_attempts.payment_id", "payment_attempts.attempt_id"]),
        ForeignKeyConstraint(["tenant_id", "resolved_by"], ["users.tenant_id", "users.id"]),
        UniqueConstraint("tenant_id", "payment_id"),
        CheckConstraint("observed_executor_status IN ('UNKNOWN', 'SUCCESS', 'DEFINITIVE_FAILURE')"),
        CheckConstraint("(reconciliation_status = 'OPEN' AND resolved_at IS NULL AND resolved_by IS NULL) OR "
                        "(reconciliation_status = 'RESOLVED' AND resolved_at IS NOT NULL AND resolved_by IS NOT NULL)"),
    )

    tenant_id: Mapped[str] = mapped_column(String(63), primary_key=True)
    reconciliation_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    payment_id: Mapped[UUID]
    attempt_id: Mapped[UUID]
    reconciliation_status: Mapped[str] = mapped_column(String(16))
    observed_executor_status: Mapped[str] = mapped_column(String(20))
    resolved_by: Mapped[str | None] = mapped_column(String(63))
    resolution_reason: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PaymentSchedule(Base):
    __tablename__ = "payment_schedule"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "payment_id"], ["payment_requests.tenant_id", "payment_requests.payment_id"]),
        UniqueConstraint("tenant_id", "payment_id"),
        CheckConstraint("status IN ('SCHEDULED', 'CLAIMED', 'BLOCKED', 'CLOSED')"),
        CheckConstraint("(status IN ('SCHEDULED', 'CLAIMED')) = (next_check_at IS NOT NULL)"),
        Index("ix_payment_schedule_due", "next_check_at", postgresql_where=text("next_check_at IS NOT NULL")),
    )

    tenant_id: Mapped[str] = mapped_column(String(63), primary_key=True)
    schedule_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    payment_id: Mapped[UUID]
    scheduled_for: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(16))
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SimulatedPaymentOperation(Base):
    __tablename__ = "simulated_payment_operations"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "operation_key"],
                             ["payment_attempts.tenant_id", "payment_attempts.operation_key"]),
        UniqueConstraint("tenant_id", "executor_reference"),
        CheckConstraint("outcome IN ('SUCCESS', 'DEFINITIVE_FAILURE', 'UNKNOWN')"),
        CheckConstraint("(confirmation_outcome IS NULL AND confirmation_at IS NULL) OR "
                        "(outcome = 'UNKNOWN' AND confirmation_at IS NOT NULL AND confirmation_outcome IS NOT NULL "
                        "AND confirmation_outcome IN ('SUCCESS', 'DEFINITIVE_FAILURE'))"),
    )

    tenant_id: Mapped[str] = mapped_column(String(63), primary_key=True)
    operation_key: Mapped[UUID] = mapped_column(primary_key=True)
    outcome: Mapped[str] = mapped_column(String(20))
    executor_reference: Mapped[str] = mapped_column(String(64))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    confirmation_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    confirmation_outcome: Mapped[str | None] = mapped_column(String(20))
