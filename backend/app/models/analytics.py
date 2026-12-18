from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKeyConstraint, Index, SmallInteger, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.models import Base


class AnalyticsEventRecord(Base):
    __tablename__ = "analytics_events"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "event_id"], ["audit_events.tenant_id", "audit_events.id"]),
        Index("ix_analytics_event_time", "tenant_id", "event_timestamp", "event_id"),
    )

    tenant_id: Mapped[str] = mapped_column(String(63), primary_key=True)
    event_id: Mapped[UUID] = mapped_column(primary_key=True)
    schema_version: Mapped[int] = mapped_column(SmallInteger)
    event_timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    payload: Mapped[dict] = mapped_column(JSONB)
    payload_hash: Mapped[str] = mapped_column(String(64))


class RiskFinding(Base):
    __tablename__ = "risk_findings"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "anchor_event_id"], ["audit_events.tenant_id", "audit_events.id"]),
        ForeignKeyConstraint(["tenant_id", "incident_id"], ["incidents.tenant_id", "incidents.incident_id"]),
        CheckConstraint("risk_score BETWEEN 0 AND 100", name="ck_risk_finding_score"),
        CheckConstraint("severity IN ('LOW','MEDIUM','HIGH','CRITICAL')", name="ck_risk_finding_severity"),
        Index("ix_risk_finding_detected", "tenant_id", "detected_at", "finding_id"),
        Index("ix_risk_finding_incident", "tenant_id", "incident_id"),
    )

    tenant_id: Mapped[str] = mapped_column(String(63), primary_key=True)
    finding_id: Mapped[UUID] = mapped_column(primary_key=True)
    anchor_event_id: Mapped[UUID]
    incident_id: Mapped[UUID]
    rule_id: Mapped[str] = mapped_column(String(2))
    rule_version: Mapped[int] = mapped_column(SmallInteger)
    severity: Mapped[str] = mapped_column(String(8))
    risk_score: Mapped[int] = mapped_column(SmallInteger)
    event_timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    vendor_id: Mapped[UUID | None]
    invoice_id: Mapped[UUID | None]
    payment_id: Mapped[UUID | None]
    details: Mapped[dict] = mapped_column(JSONB)
