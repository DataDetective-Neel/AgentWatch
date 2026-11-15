from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.models import Base


class AnalyticsDelivery(Base):
    __tablename__ = "analytics_deliveries"
    __table_args__ = (
        CheckConstraint("target IN ('local', 'snowflake')", name="ck_analytics_delivery_target"),
        CheckConstraint("status IN ('queued', 'accepted', 'dead')", name="ck_analytics_delivery_status"),
        CheckConstraint("status = 'queued' OR lease_id IS NULL", name="ck_analytics_delivery_lease"),
        CheckConstraint("(status = 'accepted') = (accepted_at IS NOT NULL)", name="ck_analytics_delivery_acceptance"),
        Index("ix_analytics_delivery_ready", "target", "available_at", "event_id",
              postgresql_where=text("status = 'queued'")),
        Index("ix_analytics_delivery_lease", "target", "lease_id", postgresql_where=text("lease_id IS NOT NULL")),
        Index("ix_analytics_delivery_tenant_attempt", "tenant_id", "target", "last_result_at"),
    )

    event_id: Mapped[UUID] = mapped_column(ForeignKey("outbox_events.event_id"), primary_key=True)
    target: Mapped[str] = mapped_column(String(9), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(63))
    status: Mapped[str] = mapped_column(String(8), server_default="queued")
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())
    lease_id: Mapped[UUID | None]
    attempts: Mapped[int] = mapped_column(server_default="0")
    retries: Mapped[int] = mapped_column(server_default="0")
    failures: Mapped[int] = mapped_column(server_default="0")
    last_error: Mapped[str | None] = mapped_column(String(64))
    last_result_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duplicate_suppressed: Mapped[bool] = mapped_column(server_default=text("false"))
