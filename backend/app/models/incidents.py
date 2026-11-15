from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKeyConstraint, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.models import Base


class Incident(Base):
    __tablename__ = "incidents"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "source_event_id"], ["audit_events.tenant_id", "audit_events.id"]),
        ForeignKeyConstraint(["tenant_id", "agent_id"], ["agent_identities.tenant_id", "agent_identities.id"]),
        ForeignKeyConstraint(["tenant_id", "assigned_reviewer_id"], ["users.tenant_id", "users.id"]),
        UniqueConstraint("tenant_id", "source_event_id", name="uq_incident_source"),
        CheckConstraint("status IN ('OPEN', 'INVESTIGATING', 'AWAITING_EVIDENCE', 'RESOLVED', 'CLOSED')",
                        name="ck_incident_status"),
        CheckConstraint("severity IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')", name="ck_incident_severity"),
        CheckConstraint("(entity_type IS NULL) = (entity_id IS NULL)", name="ck_incident_subject"),
        Index("ix_incident_tenant_created", "tenant_id", "created_at", "incident_id"),
        Index("ix_incident_tenant_status", "tenant_id", "status", "created_at"),
    )

    tenant_id: Mapped[str] = mapped_column(String(63), primary_key=True)
    incident_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    source_event_id: Mapped[UUID]
    entity_type: Mapped[str | None] = mapped_column(String(16))
    entity_id: Mapped[UUID | None]
    agent_id: Mapped[str | None] = mapped_column(String(63))
    severity: Mapped[str] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str] = mapped_column(String(500))
    assigned_reviewer_id: Mapped[str | None] = mapped_column(String(63))
    resolution_notes: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
