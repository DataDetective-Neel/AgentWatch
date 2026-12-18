from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Tenant(Base):
    __tablename__ = "tenants"

    id: Mapped[str] = mapped_column(String(63), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))


class User(Base):
    __tablename__ = "users"

    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    id: Mapped[str] = mapped_column(String(63), primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)


class Role(Base):
    __tablename__ = "roles"

    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    name: Mapped[str] = mapped_column(String(32), primary_key=True)


class UserRole(Base):
    __tablename__ = "user_roles"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "user_id"], ["users.tenant_id", "users.id"]),
        ForeignKeyConstraint(["tenant_id", "role_name"], ["roles.tenant_id", "roles.name"]),
        CheckConstraint("role_name <> 'AGENT_SERVICE'", name="ck_user_roles_human_role"),
    )

    tenant_id: Mapped[str] = mapped_column(String(63), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(63), primary_key=True)
    role_name: Mapped[str] = mapped_column(String(32), primary_key=True)


class AgentIdentity(Base):
    __tablename__ = "agent_identities"
    __table_args__ = (
        CheckConstraint("kind IN ('vendor', 'invoice', 'payment')", name="ck_agent_kind"),
    )

    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    id: Mapped[str] = mapped_column(String(63), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)


class Policy(Base):
    __tablename__ = "policies"

    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    policy_type: Mapped[str] = mapped_column(String(32), primary_key=True)


class PolicyVersion(Base):
    __tablename__ = "policy_versions"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "policy_type"], ["policies.tenant_id", "policies.policy_type"]),
        ForeignKeyConstraint(["tenant_id", "created_by"], ["users.tenant_id", "users.id"]),
        UniqueConstraint("tenant_id", "policy_type", "version", name="uq_policy_version_number"),
        UniqueConstraint("tenant_id", "id", name="uq_policy_version_tenant_id"),
        CheckConstraint("version > 0", name="ck_policy_version_positive"),
        CheckConstraint("status IN ('draft', 'active', 'retired')", name="ck_policy_version_status"),
        CheckConstraint(
            "(status = 'retired' AND retired_at IS NOT NULL AND retired_at >= effective_at)"
            " OR (status <> 'retired' AND retired_at IS NULL)",
            name="ck_policy_version_retirement",
        ),
        Index(
            "uq_policy_version_active", "tenant_id", "policy_type", unique=True,
            postgresql_where=text("status = 'active'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[str] = mapped_column(String(63))
    policy_type: Mapped[str] = mapped_column(String(32))
    version: Mapped[int]
    configuration: Mapped[dict] = mapped_column(JSONB)
    effective_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(8))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_by: Mapped[str] = mapped_column(String(63))
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "actor_id"], ["users.tenant_id", "users.id"]),
        ForeignKeyConstraint(
            ["tenant_id", "agent_id"], ["agent_identities.tenant_id", "agent_identities.id"],
            name="fk_audit_agent",
        ),
        CheckConstraint("(system_actor IS NULL AND (actor_id IS NOT NULL OR agent_id IS NOT NULL)) OR "
                        "(system_actor IS NOT NULL AND actor_id IS NULL AND "
                        "((system_actor = 'risk-engine' AND agent_id IS NULL) OR "
                        "(system_actor = 'payment-worker' AND agent_id IS NOT NULL "
                        "AND action IN ('PAYMENT_CLAIM', 'PAYMENT_SIMULATE'))))",
                        name="ck_audit_identity"),
        ForeignKeyConstraint(["tenant_id", "policy_version_id"], ["policy_versions.tenant_id", "policy_versions.id"]),
        UniqueConstraint("tenant_id", "id", name="uq_audit_event_tenant_id"),
        Index("ix_audit_tenant_occurred_at", "tenant_id", "occurred_at"),
        Index("ix_audit_tenant_trace", "tenant_id", "trace_id", "occurred_at", "id"),
        Index("ix_audit_tenant_agent_time", "tenant_id", "agent_id", "occurred_at"),
        Index("ix_audit_tenant_actor_time", "tenant_id", "actor_id", "occurred_at"),
        Index("ix_audit_tenant_policy_time", "tenant_id", "policy_version_id", "occurred_at"),
        *(Index(f"ix_audit_tenant_subject_{name}", "tenant_id", text(f"(details['result']->>'{name}_id')"))
          for name in ("vendor", "invoice", "payment", "case", "incident", "entity", "po", "receipt")),
        Index(
            "uq_audit_idempotency", "tenant_id", "agent_id", "action", "idempotency_key", unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL AND actor_id IS NULL"),
        ),
        Index(
            "uq_audit_human_idempotency", "tenant_id", "actor_id", "action", "idempotency_key", unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL AND actor_id IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[str] = mapped_column(String(63))
    actor_id: Mapped[str | None] = mapped_column(String(63))
    agent_id: Mapped[str | None] = mapped_column(String(63))
    system_actor: Mapped[str | None] = mapped_column(String(32))
    action: Mapped[str] = mapped_column(String(40))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    policy_version_id: Mapped[UUID | None]
    trace_id: Mapped[str] = mapped_column(String(32))
    outcome: Mapped[str] = mapped_column(String(16))
    details: Mapped[dict | None] = mapped_column(JSONB)
    idempotency_key: Mapped[str | None] = mapped_column(String(128))
    request_fingerprint: Mapped[str | None] = mapped_column(String(64))


class OutboxEvent(Base):
    __tablename__ = "outbox_events"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "event_id"], ["audit_events.tenant_id", "audit_events.id"]),
        Index("ix_outbox_pending", "occurred_at", postgresql_where=text("published_at IS NULL")),
    )

    event_id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(63))
    event_type: Mapped[str] = mapped_column(String(40))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    payload: Mapped[dict] = mapped_column(JSONB)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


from backend.app.models import vendors as _vendors  # Register vendor tables for Alembic.
from backend.app.models import invoices as _invoices
from backend.app.models import payments as _payments
from backend.app.models import incidents as _incidents
from backend.app.models import analytics as _analytics
from backend.app.models import analytics_delivery as _analytics_delivery
