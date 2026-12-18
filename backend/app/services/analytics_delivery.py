from collections.abc import Sequence
from datetime import datetime, timedelta
from logging import getLogger
from re import fullmatch
from typing import Literal, Protocol
from uuid import UUID, uuid4

from sqlalchemy import and_, func, literal, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, aliased, sessionmaker

from backend.app.models import AuditEvent, OutboxEvent
from backend.app.models.analytics import AnalyticsEventRecord, RiskFinding
from backend.app.models.analytics_delivery import AnalyticsDelivery

Target = Literal["local", "snowflake"]
LEASE_TIME = timedelta(seconds=90)
MAX_ATTEMPTS = 6
logger = getLogger(__name__)


class WarehouseSink(Protocol):
    def deliver(self, records: Sequence[AnalyticsEventRecord]) -> None: ...


def _enqueue_local(db: Session, limit: int) -> None:
    tracked = select(1).where(AnalyticsDelivery.event_id == OutboxEvent.event_id,
                              AnalyticsDelivery.target == "local").exists()
    candidates = select(OutboxEvent.event_id, OutboxEvent.tenant_id, literal("local")).where(
        OutboxEvent.published_at.is_(None), ~tracked,
    ).order_by(OutboxEvent.occurred_at, OutboxEvent.event_id).limit(limit).with_for_update(
        of=OutboxEvent, skip_locked=True, key_share=True,
    )
    db.execute(insert(AnalyticsDelivery).from_select(
        ["event_id", "tenant_id", "target"], candidates,
    ).on_conflict_do_nothing())


def _claim(sessions: sessionmaker[Session], target: Target, limit: int) -> UUID | None:
    with sessions.begin() as db:
        if target == "local":
            _enqueue_local(db, limit)
        now = db.scalar(select(func.clock_timestamp()))
        rows = db.execute(select(AnalyticsDelivery, AuditEvent.trace_id).join(
            AuditEvent, and_(AuditEvent.id == AnalyticsDelivery.event_id, AuditEvent.tenant_id == AnalyticsDelivery.tenant_id),
        ).where(
            AnalyticsDelivery.target == target, AnalyticsDelivery.status == "queued", AnalyticsDelivery.available_at <= now,
        ).order_by(AnalyticsDelivery.available_at, AnalyticsDelivery.event_id).limit(limit).with_for_update(
            of=AnalyticsDelivery, skip_locked=True,
        ))
        lease_id = None
        for row, trace_id in rows:
            if row.lease_id is not None:
                _record_failure(row, trace_id, now, "WORKER_LEASE_EXPIRED")
                if row.status == "dead":
                    continue
            lease_id = lease_id or uuid4()
            row.lease_id = lease_id
            if row.attempts:
                row.retries += 1
            row.attempts += 1
            row.available_at = now + max(LEASE_TIME, _retry_delay(row))
        return lease_id


def _leased_rows(db: Session, target: Target, lease_id: UUID):
    return db.execute(select(AnalyticsDelivery, OutboxEvent, AuditEvent.trace_id).join(
        OutboxEvent, and_(OutboxEvent.event_id == AnalyticsDelivery.event_id, OutboxEvent.tenant_id == AnalyticsDelivery.tenant_id),
    ).join(AuditEvent, and_(AuditEvent.id == OutboxEvent.event_id, AuditEvent.tenant_id == OutboxEvent.tenant_id)).where(
        AnalyticsDelivery.target == target, AnalyticsDelivery.lease_id == lease_id,
    ).order_by(OutboxEvent.occurred_at, OutboxEvent.event_id).with_for_update(of=AnalyticsDelivery)).all()


def _record_failure(row: AnalyticsDelivery, trace_id: str, now: datetime, code: str, *, permanent: bool = False) -> None:
    row.lease_id = None
    row.failures += 1
    row.last_error = code
    row.last_result_at = now
    if permanent or row.attempts >= MAX_ATTEMPTS:
        row.status = "dead"
    else:
        row.available_at = now + _retry_delay(row)
    safe_trace = trace_id if fullmatch(r"[0-9a-f]{32}", trace_id) else "invalid"
    logger.warning("event=analytics_delivery_failed target=%s event_id=%s trace_id=%s attempt=%s state=%s code=%s",
                   row.target, row.event_id, safe_trace, row.attempts, row.status, code)


def _retry_delay(row: AnalyticsDelivery) -> timedelta:
    base = 5 if row.target == "local" else 40
    return timedelta(seconds=min(900, base * 2 ** (row.attempts - 1)))


def _accept(row: AnalyticsDelivery, now: datetime) -> None:
    row.lease_id = None
    row.status = "accepted"
    row.accepted_at = row.last_result_at = now
    row.last_error = None


def _claimed_projections(target: Target, lease_id: UUID):
    return select(AnalyticsEventRecord).join(
        AnalyticsDelivery, and_(AnalyticsDelivery.tenant_id == AnalyticsEventRecord.tenant_id,
                                AnalyticsDelivery.event_id == AnalyticsEventRecord.event_id),
    ).where(AnalyticsDelivery.target == target, AnalyticsDelivery.lease_id == lease_id)


def _process_local(sessions: sessionmaker[Session], lease_id: UUID) -> bool:
    from backend.app.services.analytics import InvalidAnalyticsEvent, process_analytics_batch

    succeeded = True
    accepted = 0
    with sessions.begin() as db:
        db.execute(text("SET LOCAL lock_timeout = '5s'"))
        rows = {outbox.event_id: (row, outbox, trace_id) for row, outbox, trace_id in _leased_rows(db, "local", lease_id)}
        while rows:
            try:
                with db.begin_nested():
                    existing = set(db.scalars(_claimed_projections("local", lease_id)
                                              .with_only_columns(AnalyticsEventRecord.event_id)))
                    process_analytics_batch(db, [outbox for _, outbox, _ in rows.values()])
                    now = db.scalar(select(func.clock_timestamp()))
                    db.execute(insert(AnalyticsDelivery).values([
                        {"event_id": row.event_id, "tenant_id": row.tenant_id, "target": "snowflake"}
                        for row, _, _ in rows.values()
                    ]).on_conflict_do_nothing())
                    for row, _, _ in rows.values():
                        row.duplicate_suppressed = row.event_id in existing
                        _accept(row, now)
                accepted = len(rows)
                break
            except InvalidAnalyticsEvent as error:
                if error.event_id not in rows:
                    break
                row, _, trace_id = rows.pop(error.event_id)
                _record_failure(row, trace_id, db.scalar(select(func.clock_timestamp())), error.code, permanent=True)
                succeeded = False
            except Exception:
                break
        if rows and not accepted:
            now = db.scalar(select(func.clock_timestamp()))
            for row, _, trace_id in rows.values():
                _record_failure(row, trace_id, now, "LOCAL_PROCESSING_FAILED")
            succeeded = False
    if accepted:
        logger.info("event=analytics_delivery_accepted target=local count=%s", accepted)
    return succeeded


def _process_remote(sessions: sessionmaker[Session], sink: WarehouseSink, lease_id: UUID) -> bool:
    from backend.app.services.snowflake import SnowflakeDeliveryError

    with sessions.begin() as db:
        rows = _leased_rows(db, "snowflake", lease_id)
        if not rows:
            return True
        records = db.scalars(_claimed_projections("snowflake", lease_id)).all()
        try:
            if len(records) != len(rows):
                raise RuntimeError("Missing local projection")
            sink.deliver(records)
        except SnowflakeDeliveryError as error:
            code, permanent = error.code, not error.retryable
        except Exception:
            code, permanent = "SNOWFLAKE_DELIVERY_FAILED", False
        else:
            now = db.scalar(select(func.clock_timestamp()))
            for row, outbox, _ in rows:
                _accept(row, now)
                outbox.published_at = now
            code = None

        if code is not None:
            now = db.scalar(select(func.clock_timestamp()))
            for row, _, trace_id in rows:
                _record_failure(row, trace_id, now, code, permanent=permanent)
            return False
    logger.info("event=analytics_delivery_accepted target=snowflake count=%s", len(rows))
    return True


def poll_analytics(sessions: sessionmaker[Session], sink: WarehouseSink | None = None, *, batch_size: int = 100) -> bool:
    if not 1 <= batch_size <= 500:
        raise ValueError("batch_size must be between 1 and 500")
    lease_id = _claim(sessions, "local", batch_size)
    succeeded = lease_id is None or _process_local(sessions, lease_id)
    if sink is None:
        return succeeded

    # Keep the writer lock through the separately committed claim and delivery acknowledgment.
    with sessions.begin() as guard:
        acquired = guard.scalar(select(func.pg_try_advisory_xact_lock(
            func.hashtextextended("agentwatch.analytics.snowflake-writer", 0),
        )))
        if acquired:
            lease_id = _claim(sessions, "snowflake", batch_size)
            if lease_id is not None:
                succeeded = _process_remote(sessions, sink, lease_id) and succeeded
    return succeeded


def requeue_delivery(db: Session, tenant_id: str, event_id: UUID, target: Target) -> bool:
    if target not in ("local", "snowflake"):
        raise ValueError("Invalid analytics delivery target")
    return db.scalar(update(AnalyticsDelivery).where(
        AnalyticsDelivery.tenant_id == tenant_id, AnalyticsDelivery.event_id == event_id,
        AnalyticsDelivery.target == target, AnalyticsDelivery.status == "dead",
    ).values(status="queued", attempts=0, available_at=func.clock_timestamp()).returning(AnalyticsDelivery.event_id)) is not None


def _seconds(delta: timedelta | None) -> float | None:
    return None if delta is None else max(0.0, round(delta.total_seconds(), 3))


def delivery_metrics(db: Session, tenant_id: str, mode: Target) -> dict:
    local, remote = aliased(AnalyticsDelivery), aliased(AnalyticsDelivery)
    local_pending = and_(OutboxEvent.published_at.is_(None), or_(local.status.is_(None), local.status == "queued"))
    remote_pending = and_(OutboxEvent.published_at.is_(None), or_(local_pending, remote.status == "queued"))
    pending = remote_pending if mode == "snowflake" else local_pending
    selected = (local, remote) if mode == "snowflake" else (local,)
    head = db.execute(select(
        func.count().filter(pending).label("pending"),
        func.count().filter(local_pending).label("local_pending"),
        func.count().filter(or_(*(row.status == "dead" for row in selected))).label("dead"),
        func.coalesce(func.sum(sum(func.coalesce(row.retries, 0) for row in selected)), 0).label("retries"),
        func.coalesce(func.sum(sum(func.coalesce(row.failures, 0) for row in selected)), 0).label("failures"),
        func.count().filter(local.duplicate_suppressed).label("duplicates"),
        func.statement_timestamp().label("now"),
        func.min(OutboxEvent.occurred_at).filter(pending).label("ingestion_oldest"),
        func.min(OutboxEvent.occurred_at).filter(local_pending).label("correlation_oldest"),
        func.avg(remote.accepted_at - OutboxEvent.occurred_at).label("average_delivery"),
    ).select_from(OutboxEvent).outerjoin(local, and_(
        local.event_id == OutboxEvent.event_id, local.tenant_id == OutboxEvent.tenant_id, local.target == "local",
    )).outerjoin(remote, and_(
        remote.event_id == OutboxEvent.event_id, remote.tenant_id == OutboxEvent.tenant_id, remote.target == "snowflake",
    )).where(OutboxEvent.tenant_id == tenant_id)).one()
    snowflake_status = "disabled"
    if mode == "snowflake":
        # A successful newer batch must not hide an older quarantined or
        # retrying event. Availability describes the whole tenant pipeline.
        unresolved = db.scalar(select(AnalyticsDelivery.event_id).where(
            AnalyticsDelivery.tenant_id == tenant_id, AnalyticsDelivery.target == "snowflake",
            AnalyticsDelivery.status != "accepted", AnalyticsDelivery.last_error.is_not(None),
        ).limit(1))
        latest = db.execute(select(AnalyticsDelivery.last_error).where(
            AnalyticsDelivery.tenant_id == tenant_id, AnalyticsDelivery.target == "snowflake",
            AnalyticsDelivery.last_result_at.is_not(None),
        ).order_by(AnalyticsDelivery.last_result_at.desc(), AnalyticsDelivery.event_id).limit(1)).one_or_none()
        snowflake_status = "failing" if unresolved is not None else "unverified" if latest is None else "available"
    return {
        "mode": mode,
        "pending_outbox": head.pending,
        "local_pending": head.local_pending,
        "retries": head.retries,
        "delivery_failures": head.failures,
        "dead_letter_events": head.dead,
        "snowflake_status": snowflake_status,
        "ingestion_lag_seconds": _seconds(head.now - head.ingestion_oldest) if head.ingestion_oldest else None,
        "correlation_lag_seconds": _seconds(head.now - head.correlation_oldest) if head.correlation_oldest else None,
        "delivery_latency_seconds": _seconds(head.average_delivery) if mode == "snowflake" else None,
        "risk_findings_generated": db.scalar(select(func.count()).select_from(RiskFinding).where(
            RiskFinding.tenant_id == tenant_id,
        )),
        "duplicate_events_suppressed": head.duplicates,
    }
