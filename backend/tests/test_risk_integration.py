import pytest
from sqlalchemy import func, select

from backend.app.models import AuditEvent, OutboxEvent
from backend.app.models.analytics import RiskFinding
from conftest import auth
from test_invoices import ROOT, procurement  # noqa: F401
from test_payments import payments, prepare, propose_payment  # noqa: F401

RISK = f"{ROOT}/risk"


def test_risk_api_is_empty_and_tenant_authorized(api, monkeypatch):
    client, tokens, _ = api
    admin = auth(tokens, "company-admin")
    assert client.get(f"{RISK}/summary").status_code == 401
    assert client.get(f"{RISK}/summary", headers=auth(tokens, "department-manager")).status_code == 403
    assert client.get(RISK.replace("apex-manufacturing", "another-company") + "/summary", headers=admin).status_code == 403
    result = client.get(f"{RISK}/summary", headers=admin)
    assert result.status_code == 200
    assert result.json() == {"open_findings": 0, "high_severity_findings": 0, "affected_vendors": 0,
                             "related_invoices": 0, "related_payments": 0, "by_rule": [], "trend": []}
    assert client.get(f"{RISK}/findings?limit=0", headers=admin).status_code == 422
    monkeypatch.setenv("ANALYTICS_MODE", "local")
    result = client.get(f"{RISK}/pipeline", headers=admin)
    assert result.status_code == 200, result.text
    metrics = result.json()
    assert metrics["mode"] == "local" and metrics["snowflake_status"] == "disabled"
    assert metrics["pending_outbox"] == metrics["local_pending"] > 0


@pytest.mark.reliability
def test_late_bank_change_opens_evidence_backed_incident_once(payments):
    from backend.app.services.analytics import process_analytics_batch

    api = payments[0]
    client, tokens, sessions = api
    payment = propose_payment(api, prepare(payments, 85_000_000))
    admin = auth(tokens, "company-admin")
    with sessions.begin() as db:
        all_outbox = db.scalars(select(OutboxEvent).order_by(OutboxEvent.occurred_at, OutboxEvent.event_id)).all()
        event = next(row for row in all_outbox if row.event_type == "VENDOR_BANK_CHANGE")
        other = [row for row in all_outbox if row is not event]
        assert process_analytics_batch(db, other) == len(other)
        assert db.scalar(select(func.count()).select_from(RiskFinding).where(RiskFinding.rule_id == "R1")) == 0
        assert process_analytics_batch(db, [event]) == 1

    result = client.get(f"{RISK}/findings?rule_id=R1&limit=1", headers=admin)
    assert result.status_code == 200, result.text
    assert result.json()["total"] == 1
    listing = result.json()["items"][0]
    url = f"{RISK}/findings/{listing['finding_id']}"
    finding = client.get(url, headers=admin).json()
    assert finding["payment_id"] == payment["payment_id"]
    types = [event["event_type"] for event in finding["events"]]
    assert types.index("VENDOR_BANK_CHANGED") < types.index("PAYMENT_PROPOSED")
    incident_url = ROOT + "/incidents/" + finding["incident_id"]
    initial = client.get(incident_url + "/timeline", headers=admin).json()
    assert initial[0]["actor_id"] == "risk-engine"
    for previous, current in [("OPEN", "INVESTIGATING"), ("INVESTIGATING", "RESOLVED")]:
        response = client.patch(incident_url, headers=admin, json={"expected_status": previous, "status": current,
                                "reason": "Checked the retained bank verification evidence"})
        assert response.status_code == 200, response.text

    with sessions.begin() as db:
        outbox = db.scalars(select(OutboxEvent)).all()
        process_analytics_batch(db, outbox)
        emitted = select(func.count()).select_from(AuditEvent).where(
            AuditEvent.action == "RISK_FINDING_CREATED",
            AuditEvent.details["result"]["finding_id"].astext == finding["finding_id"],
        )
        assert db.scalar(emitted) == 1
    assert client.get(url, headers=admin).json()["status"] == "RESOLVED"
    assert client.get(f"{ROOT}/payments/{payment['payment_id']}", headers=admin).json()["status"] == "PENDING_APPROVAL"


def test_synthetic_month_replays_without_duplicate_findings(api):
    from backend.app.services.analytics import process_analytics_batch
    from scripts.demo_analytics import DEMO_TENANT, seed_demo

    client, tokens, sessions = api
    with sessions.begin() as db:
        token, count = seed_demo(db)
        assert token is not None
        assert count >= 180
        next_token, next_count = seed_demo(db)
        if next_token is not None:
            pytest.fail("Synthetic seed issued a credential again on replay")
        assert next_count == 0
        source = db.scalars(select(OutboxEvent).where(OutboxEvent.tenant_id == DEMO_TENANT)).all()
        assert process_analytics_batch(db, source) == count
        assert process_analytics_batch(db, source) == 0
    synthetic = ROOT.replace("apex-manufacturing", DEMO_TENANT) + "/risk/findings"
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get(synthetic, headers=auth(tokens, "company-admin")).status_code == 403
    response = client.get(synthetic, headers=headers)
    assert response.status_code == 200, response.text
    records = response.json()["items"]
    assert {row["rule_id"] for row in records} == {"R1", "R2", "R3", "R4", "R5", "R6"}
