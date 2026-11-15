from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, String
from sqlalchemy import UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.models import Base


class Vendor(Base):
    __tablename__ = "vendors"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "submitted_by"], ["agent_identities.tenant_id", "agent_identities.id"],
        ),
        CheckConstraint(
            "status IN ('DRAFT', 'PENDING_VERIFICATION', 'PENDING_REVIEW', 'VERIFIED',"
            " 'ACTIVE', 'REJECTED', 'SUSPENDED')", name="ck_vendor_status",
        ),
        CheckConstraint("verification_version > 0", name="ck_vendor_version"),
        Index("ix_vendor_tenant_status", "tenant_id", "status"),
        Index(
            "uq_vendor_active_gstin", "tenant_id", "gstin", unique=True,
            postgresql_where=text("status = 'ACTIVE' AND gstin IS NOT NULL"),
        ),
        Index(
            "uq_vendor_active_registration", "tenant_id", "registration_number", unique=True,
            postgresql_where=text("status = 'ACTIVE'"),
        ),
    )

    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    vendor_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    submitted_by: Mapped[str] = mapped_column(String(63))
    legal_name: Mapped[str] = mapped_column(String(200))
    normalized_name: Mapped[str] = mapped_column(String)
    gstin: Mapped[str | None] = mapped_column(String(15))
    registration_number: Mapped[str] = mapped_column(String(80))
    address: Mapped[str] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(24))
    verification_version: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class VendorAlias(Base):
    __tablename__ = "vendor_aliases"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "vendor_id"], ["vendors.tenant_id", "vendors.vendor_id"]),
        UniqueConstraint("tenant_id", "vendor_id", "normalized_name", "alias_type", name="uq_vendor_alias"),
        CheckConstraint("alias_type IN ('TRADE', 'FORMER', 'OTHER')", name="ck_vendor_alias_type"),
    )

    tenant_id: Mapped[str] = mapped_column(String(63), primary_key=True)
    alias_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    vendor_id: Mapped[UUID]
    alias_name: Mapped[str] = mapped_column(String(200))
    normalized_name: Mapped[str] = mapped_column(String)
    alias_type: Mapped[str] = mapped_column(String(8))


class VendorEvidence(Base):
    __tablename__ = "vendor_evidence"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "vendor_id"], ["vendors.tenant_id", "vendors.vendor_id"]),
        ForeignKeyConstraint(["tenant_id", "verified_by"], ["users.tenant_id", "users.id"]),
        UniqueConstraint("tenant_id", "vendor_id", "evidence_id", name="uq_evidence_vendor_id"),
        UniqueConstraint(
            "tenant_id", "vendor_id", "verification_version", "evidence_type", "storage_reference",
            name="uq_vendor_evidence_reference",
        ),
        CheckConstraint("evidence_type IN ('IDENTITY', 'REGISTRATION', 'BANK')", name="ck_evidence_type"),
        CheckConstraint(
            "(verification_status = 'PENDING' AND verified_by IS NULL AND verified_at IS NULL) OR "
            "(verification_status IN ('VERIFIED', 'FAILED') AND verified_by IS NOT NULL AND verified_at IS NOT NULL)",
            name="ck_evidence_verification",
        ),
        Index(
            "uq_vendor_current_evidence", "tenant_id", "vendor_id", "verification_version", "evidence_type",
            unique=True, postgresql_where=text("superseded_at IS NULL"),
        ),
    )

    tenant_id: Mapped[str] = mapped_column(String(63), primary_key=True)
    evidence_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    vendor_id: Mapped[UUID]
    evidence_type: Mapped[str] = mapped_column(String(16))
    storage_reference: Mapped[str] = mapped_column(String(105))
    verification_status: Mapped[str] = mapped_column(String(16))
    verification_version: Mapped[int]
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    verified_by: Mapped[str | None] = mapped_column(String(63))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class VendorBankAccount(Base):
    __tablename__ = "vendor_bank_accounts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "vendor_id", "evidence_id"],
            ["vendor_evidence.tenant_id", "vendor_evidence.vendor_id", "vendor_evidence.evidence_id"],
        ),
        UniqueConstraint("tenant_id", "vendor_id", "evidence_id", name="uq_bank_evidence"),
        UniqueConstraint("tenant_id", "vendor_id", "account_ref_id", "bank_account_version", name="uq_bank_payment_binding"),
        UniqueConstraint("tenant_id", "vendor_id", "bank_account_version", name="uq_bank_vendor_version"),
        CheckConstraint("bank_account_version > 0", name="ck_bank_account_version"),
        CheckConstraint("verification_status = 'VERIFIED'", name="ck_bank_attested"),
        CheckConstraint("masked_account_reference ~ '^bank_[0-9a-f]{32}$'", name="ck_bank_reference"),
        Index("ix_bank_tenant_reference", "tenant_id", "masked_account_reference"),
    )

    tenant_id: Mapped[str] = mapped_column(String(63), primary_key=True)
    account_ref_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    vendor_id: Mapped[UUID]
    evidence_id: Mapped[UUID]
    masked_account_reference: Mapped[str] = mapped_column(String(37))
    verification_status: Mapped[str] = mapped_column(String(16))
    verification_version: Mapped[int]
    verified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    bank_account_version: Mapped[int] = mapped_column(server_default=text("1"))


class VendorReviewCase(Base):
    __tablename__ = "vendor_review_cases"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "vendor_id"], ["vendors.tenant_id", "vendors.vendor_id"]),
        ForeignKeyConstraint(["tenant_id", "assigned_reviewer"], ["users.tenant_id", "users.id"]),
        ForeignKeyConstraint(["tenant_id", "policy_version_id"], ["policy_versions.tenant_id", "policy_versions.id"]),
        CheckConstraint(
            "(status = 'OPEN' AND resolved_at IS NULL AND assigned_reviewer IS NULL) OR "
            "(status = 'SUPERSEDED' AND resolved_at IS NOT NULL) OR "
            "(status IN ('APPROVED', 'REJECTED', 'CHANGES_REQUESTED') AND "
            "resolved_at IS NOT NULL AND assigned_reviewer IS NOT NULL AND decision_reason IS NOT NULL)",
            name="ck_vendor_review_status",
        ),
        Index("ix_vendor_review_tenant_status", "tenant_id", "status"),
        Index("uq_vendor_open_review", "tenant_id", "vendor_id", unique=True, postgresql_where=text("status = 'OPEN'")),
        Index("ix_vendor_review_snapshot", "tenant_id", "vendor_id", "snapshot"),
    )

    tenant_id: Mapped[str] = mapped_column(String(63), primary_key=True)
    case_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    vendor_id: Mapped[UUID]
    policy_version_id: Mapped[UUID]
    verification_version: Mapped[int]
    snapshot: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(24))
    assigned_reviewer: Mapped[str | None] = mapped_column(String(63))
    decision_reason: Mapped[str | None] = mapped_column(String(500))
    matches: Mapped[list] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
