from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event
from uuid import uuid4

import pytest
from sqlalchemy import select, update

from backend.app.models import AgentIdentity, OutboxEvent, Tenant
from backend.app.models.analytics import AnalyticsEventRecord
from test_analytics_events import TENANT, source

pytestmark = pytest.mark.reliability


@pytest.fixture
def sessions(database):
    _, sessions = database
    with sessions.begin() as db:
        db.add(Tenant(id=TENANT, name="Delivery Test"))
        db.flush()
        db.add(AgentIdentity(tenant_id=TENANT, id="vendor-agent-01", kind="vendor", token_hash=uuid4().hex))
    return sessions


def enqueue(db, *, invalid=False):
    audit, outbox = source("VENDOR_CREATE", {"vendor_id": str(uuid4()), "executed": True})
    if invalid:
        outbox.payload["tenant_id"] = "incorrect-tenant"
    db.add(audit)
    db.flush()
    db.add(outbox)
    return audit.id


def ready_again(db, target):
    from backend.app.models.analytics_delivery import AnalyticsDelivery

    db.execute(update(AnalyticsDelivery).where(
        AnalyticsDelivery.tenant_id == TENANT, AnalyticsDelivery.target == target,
    ).values(available_at=datetime.now(UTC) - timedelta(seconds=1)))


class Warehouse:
    def __init__(self):
        self.records = {}

    def deliver(self, records):
        for record in records:
            self.records[record.tenant_id, record.event_id] = record.payload


def test_warehouse_outage_preserves_queue_and_local_progress(sessions, caplog):
    from backend.app.services.analytics_delivery import delivery_metrics, poll_analytics

    with sessions.begin() as db:
        first = enqueue(db)

    class Down:
        def deliver(self, records):
            raise RuntimeError("secret connection details")

    assert not poll_analytics(sessions, Down())
    with sessions.begin() as db:
        assert db.get(AnalyticsEventRecord, (TENANT, first)) is not None
        assert db.get(OutboxEvent, first).published_at is None
        metrics = delivery_metrics(db, TENANT, "snowflake")
        assert metrics["pending_outbox"] == 1
        assert metrics["local_pending"] == 0
        assert metrics["delivery_failures"] == 1
        assert metrics["snowflake_status"] == "failing"
        assert delivery_metrics(db, "another-tenant", "snowflake")["delivery_failures"] == 0
        second = enqueue(db)

    warehouse = Warehouse()
    assert poll_analytics(sessions, warehouse)
    with sessions.begin() as db:
        assert db.get(AnalyticsEventRecord, (TENANT, second)) is not None
        assert db.get(OutboxEvent, first).published_at is None
        assert db.get(OutboxEvent, second).published_at is not None
        assert delivery_metrics(db, TENANT, "snowflake")["snowflake_status"] == "failing"
        ready_again(db, "snowflake")

    assert poll_analytics(sessions, warehouse)
    with sessions() as db:
        assert db.get(OutboxEvent, first).published_at is not None
        assert delivery_metrics(db, TENANT, "snowflake")["retries"] == 1
        assert delivery_metrics(db, TENANT, "snowflake")["snowflake_status"] == "available"
    assert set(warehouse.records) == {(TENANT, first), (TENANT, second)}
    assert "secret connection details" not in caplog.text


def test_warehouse_receipt_lost_after_worker_crash_is_replayed(sessions):
    from backend.app.services.analytics_delivery import poll_analytics

    class WorkerCrash(BaseException):
        pass

    class InterruptedWarehouse(Warehouse):
        interrupted = False

        def deliver(self, records):
            super().deliver(records)
            if not self.interrupted:
                self.interrupted = True
                raise WorkerCrash()

    with sessions.begin() as db:
        event_id = enqueue(db)

    warehouse = InterruptedWarehouse()
    with pytest.raises(WorkerCrash):
        poll_analytics(sessions, warehouse)
    assert poll_analytics(sessions, warehouse)  # The outstanding lease is still in force.
    with sessions.begin() as db:
        assert db.get(OutboxEvent, event_id).published_at is None
        ready_again(db, "snowflake")
    assert poll_analytics(sessions, warehouse)
    with sessions() as db:
        assert db.get(OutboxEvent, event_id).published_at is not None
    assert list(warehouse.records) == [(TENANT, event_id)]


def test_concurrent_worker_skips_outbox_lock_and_serializes_warehouse_sends(sessions):
    from backend.app.services.analytics_delivery import poll_analytics

    with sessions.begin() as db:
        locked, free = enqueue(db), enqueue(db)
    sending, release = Event(), Event()

    class SlowWarehouse(Warehouse):
        def deliver(self, records):
            assert not sending.is_set()
            sending.set()
            assert release.wait(8)
            super().deliver(records)

    warehouse = SlowWarehouse()
    with ThreadPoolExecutor(max_workers=2) as pool, sessions.begin() as lock:
        lock.scalar(select(OutboxEvent).where(OutboxEvent.event_id == locked).with_for_update())
        worker = pool.submit(poll_analytics, sessions, warehouse)
        try:
            assert sending.wait(8)
            with sessions.begin() as db:
                later = enqueue(db)
            assert pool.submit(poll_analytics, sessions, warehouse).result(timeout=5)
            with sessions() as db:
                assert db.get(AnalyticsEventRecord, (TENANT, locked)) is None
                assert db.get(AnalyticsEventRecord, (TENANT, free)) is not None
                assert db.get(AnalyticsEventRecord, (TENANT, later)) is not None
                assert db.get(OutboxEvent, later).published_at is None
        finally:
            release.set()
        assert worker.result(timeout=5)
    assert poll_analytics(sessions, Warehouse())
    with sessions() as db:
        assert db.get(OutboxEvent, locked).published_at is not None
        assert db.get(OutboxEvent, later).published_at is not None


def test_invalid_event_quarantined_with_safe_error_and_targeted_requeue(sessions, caplog):
    from backend.app.services.analytics_delivery import delivery_metrics, poll_analytics, requeue_delivery

    with sessions.begin() as db:
        invalid, valid = enqueue(db, invalid=True), enqueue(db)

    assert not poll_analytics(sessions)
    with sessions.begin() as db:
        metrics = delivery_metrics(db, TENANT, "local")
        assert metrics["dead_letter_events"] == 1
        assert metrics["pending_outbox"] == 0
        assert db.get(AnalyticsEventRecord, (TENANT, valid)) is not None
        assert db.get(OutboxEvent, valid).published_at is None
        assert not requeue_delivery(db, "another-tenant", invalid, "local")
        assert not requeue_delivery(db, TENANT, invalid, "snowflake")
        outbox = db.get(OutboxEvent, invalid)
        outbox.payload = dict(outbox.payload, tenant_id=TENANT)
        assert requeue_delivery(db, TENANT, invalid, "local")

    assert poll_analytics(sessions)
    with sessions() as db:
        assert db.get(AnalyticsEventRecord, (TENANT, invalid)) is not None
        assert delivery_metrics(db, TENANT, "local")["dead_letter_events"] == 0
    assert "INVALID_ANALYTICS_EVENT" in caplog.text
    assert "incorrect-tenant" not in caplog.text


def test_local_worker_uses_no_financial_tenant_row_lock(sessions):
    from backend.app.services.analytics_delivery import poll_analytics

    with sessions.begin() as db:
        event_id = enqueue(db)

    with ThreadPoolExecutor() as pool, sessions.begin() as financial_transaction:
        financial_transaction.scalar(select(Tenant).where(Tenant.id == TENANT).with_for_update())
        assert pool.submit(poll_analytics, sessions).result(timeout=5)
    with sessions() as db:
        assert db.get(AnalyticsEventRecord, (TENANT, event_id)) is not None


def test_exhausted_delivery_stays_dead_until_targeted_requeue(sessions):
    from backend.app.models.analytics_delivery import AnalyticsDelivery
    from backend.app.services.analytics_delivery import MAX_ATTEMPTS, delivery_metrics, poll_analytics, requeue_delivery

    class Down:
        def deliver(self, records):
            raise RuntimeError("warehouse unavailable")

    with sessions.begin() as db:
        event_id = enqueue(db)
    for _ in range(MAX_ATTEMPTS):
        assert not poll_analytics(sessions, Down())
        with sessions.begin() as db:
            ready_again(db, "snowflake")

    warehouse = Warehouse()
    assert poll_analytics(sessions, warehouse)
    assert not warehouse.records
    with sessions.begin() as db:
        later = enqueue(db)
    assert poll_analytics(sessions, warehouse)
    with sessions.begin() as db:
        delivery = db.get(AnalyticsDelivery, (event_id, "snowflake"))
        assert delivery.attempts == delivery.failures == MAX_ATTEMPTS
        assert db.get(OutboxEvent, event_id).published_at is None
        assert delivery_metrics(db, TENANT, "snowflake")["snowflake_status"] == "failing"
        assert requeue_delivery(db, TENANT, event_id, "snowflake")

    assert poll_analytics(sessions, warehouse)
    assert set(warehouse.records) == {(TENANT, event_id), (TENANT, later)}


def test_existing_projection_is_counted_once_and_remains_eligible_for_snowflake(sessions):
    from backend.app.services.analytics_delivery import delivery_metrics, poll_analytics
    from backend.app.services.analytics_events import project_batch

    with sessions.begin() as db:
        event_id = enqueue(db)
    with sessions.begin() as db:
        project_batch(db, [db.get(OutboxEvent, event_id)])

    assert poll_analytics(sessions)
    assert poll_analytics(sessions)
    warehouse = Warehouse()
    assert poll_analytics(sessions, warehouse)
    with sessions() as db:
        assert delivery_metrics(db, TENANT, "local")["duplicate_events_suppressed"] == 1
    assert list(warehouse.records) == [(TENANT, event_id)]
