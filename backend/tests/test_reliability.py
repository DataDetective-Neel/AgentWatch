from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text

from backend.app.main import create_app
from backend.app.services import payments as workflow
from backend.app.services.payment_worker import process_payment
from conftest import auth, race
from test_invoices import procurement  # noqa: F401
from test_payments import AGENT, FINANCE, PAYMENTS, payment_status, payments, poll, prepare, propose_payment, schedule  # noqa: F401

pytestmark = pytest.mark.reliability


def test_concurrent_approve_and_reject_cannot_both_commit(payments):
    api = payments[0]
    client, tokens, sessions = api
    payment = propose_payment(api, prepare(payments, 85_000_000))
    path = f"{PAYMENTS}/{payment['payment_id']}/approval"

    def review(decision):
        return client.post(path, headers=auth(tokens, FINANCE), json={
            "decision": decision, "payment_version": payment["payment_version"], "reason": "Concurrent review",
        })

    results = race(review, "APPROVE", "REJECT")
    assert sorted(result.status_code for result in results) == [200, 409]
    winner = next(result.json() for result in results if result.status_code == 200)
    assert winner["status"] == {"APPROVE": "APPROVED", "REJECT": "REJECTED"}[winner["approval_decision"]]
    assert payment_status(api, payment) == winner["status"]
    with sessions() as db:
        assert db.execute(text("SELECT decision, reviewer_id FROM payment_approvals")).one() == (
            winner["approval_decision"], FINANCE,
        )
        assert db.scalar(text("""
            SELECT count(*) FROM audit_events a JOIN outbox_events o ON o.event_id = a.id
            WHERE a.action = 'PAYMENT_REVIEW' AND (a.details->'result'->>'executed')::boolean
        """)) == 1


def test_postgres_disconnect_rolls_back_and_api_restart_accepts_retry(payments):
    api = payments[0]
    client, tokens, sessions = api
    invoice_id = prepare(payments)
    settings = client.app.state.settings
    headers = auth(tokens, AGENT) | {"Idempotency-Key": "interrupted-proposal"}
    terminated = []

    def disconnect(connection, _cursor, statement, *_args):
        if statement.startswith("INSERT INTO outbox_events"):
            pid = connection.connection.driver_connection.info.backend_pid
            with sessions() as db:
                terminated.append(db.scalar(text("SELECT pg_terminate_backend(:pid, 5000)"), {"pid": pid}))

    with TestClient(create_app(settings), raise_server_exceptions=False) as interrupted:
        event.listen(interrupted.app.state.sessions.kw["bind"], "before_cursor_execute", disconnect)
        failed = interrupted.post(PAYMENTS, headers=headers, json={"invoice_id": invoice_id})
    assert terminated == [True]
    assert failed.status_code == 503
    assert failed.json() == {"detail": "Database operation failed"}
    with sessions() as db:
        assert db.scalar(text("SELECT count(*) FROM payment_requests")) == 0
        assert db.scalar(text("SELECT count(*) FROM audit_events WHERE action = 'PAYMENT_PROPOSE'")) == 0
        assert db.scalar(text("SELECT count(*) FROM outbox_events WHERE event_type = 'PAYMENT_PROPOSE'")) == 0

    with TestClient(create_app(settings)) as restarted:
        retry = restarted.post(PAYMENTS, headers=headers, json={"invoice_id": invoice_id})
        assert retry.status_code == 201
        assert restarted.post(PAYMENTS, headers=headers, json={"invoice_id": invoice_id}).json() == retry.json()
    with sessions() as db:
        assert db.scalar(text("SELECT count(*) FROM payment_requests")) == 1
        assert db.scalar(text("""
            SELECT count(*) FROM audit_events a JOIN outbox_events o ON o.event_id = a.id
            WHERE a.action = 'PAYMENT_PROPOSE' AND a.trace_id = :trace AND a.tenant_id = o.tenant_id
        """), {"trace": retry.headers["X-Trace-ID"]}) == 1


def test_worker_crash_after_simulator_write_resumes_original_claim(payments, monkeypatch):
    api = payments[0]
    sessions = api[2]
    payment = propose_payment(api, prepare(payments))
    schedule(api, payment)
    simulate = workflow.simulate_payment

    def interrupted(*args):
        simulate(*args)
        raise SystemExit("worker interrupted before commit")

    with monkeypatch.context() as patch:
        patch.setattr(workflow, "simulate_payment", interrupted)
        with pytest.raises(SystemExit, match="worker interrupted before commit"):
            process_payment(sessions, "apex-manufacturing", UUID(payment["payment_id"]))
    assert payment_status(api, payment) == "EXECUTING"
    with sessions() as db:
        operation_key = db.scalar(text("SELECT operation_key FROM payment_attempts WHERE status = 'CLAIMED'"))
        assert operation_key == UUID(payment["payment_id"])
        assert db.scalar(text("SELECT count(*) FROM simulated_payment_operations")) == 0
        assert db.scalar(text("SELECT count(*) FROM audit_events WHERE action = 'PAYMENT_SIMULATE'")) == 0

    assert poll(api) and poll(api)
    assert payment_status(api, payment) == "PAID"
    with sessions() as db:
        assert db.scalars(text("SELECT operation_key FROM simulated_payment_operations")).all() == [operation_key]
        assert db.scalar(text("SELECT count(*) FROM outbox_events WHERE event_type = 'PAYMENT_SIMULATE'")) == 1
