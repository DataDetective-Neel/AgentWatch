from uuid import uuid4

from conftest import auth
from scripts.seed import TENANT_ID

ROOT = f"/api/v1/tenants/{TENANT_ID}"


def test_session_uses_authenticated_human_identity(api):
    client, tokens, _ = api
    endpoint = "/api/v1/session"
    assert client.get(endpoint).status_code == 401
    assert client.get(endpoint, headers=auth(tokens, "vendor-agent-01")).status_code == 403
    response = client.get(endpoint, headers=auth(tokens, "company-admin"))
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "tenant_id": TENANT_ID, "company_name": "Apex Manufacturing Pvt. Ltd.",
        "user_id": "company-admin", "roles": ["COMPANY_ADMIN"],
    }


def test_incident_lifecycle_audit_and_export(api):
    client, tokens, sessions = api
    from sqlalchemy import select
    from backend.app.models import AuditEvent, OutboxEvent

    admin = auth(tokens, "company-admin")
    finance = auth(tokens, "finance-manager")
    with sessions() as db:
        source_id = str(db.scalar(select(AuditEvent.id).where(AuditEvent.tenant_id == TENANT_ID)))
    payload = {"source_event_id": source_id, "reason": "Review the policy rollout"}
    assert client.post(f"{ROOT}/incidents", headers=finance, json=payload).status_code == 403
    assert client.post(f"{ROOT}/incidents", headers=admin,
                       json=payload | {"source_event_id": str(uuid4())}).status_code == 404
    response = client.post(f"{ROOT}/incidents", headers=admin, json=payload)
    assert response.status_code == 201, response.text
    incident = response.json()
    assert incident["status"] == "OPEN" and incident["source_event_id"] == source_id
    assert client.post(f"{ROOT}/incidents", headers=admin, json=payload).status_code == 409
    url = f"{ROOT}/incidents/{incident['incident_id']}"
    assert client.get(url.replace(TENANT_ID, "another-tenant"), headers=admin).status_code == 403
    update = {"expected_status": "OPEN", "expected_updated_at": incident["updated_at"],
              "reason": "Verified the rollout log", "assigned_reviewer_id": "auditor"}
    assert client.patch(url, headers=admin, json=update | {"status": "CLOSED"}).status_code == 409
    assert client.patch(url, headers=admin, json=update | {"status": "INVESTIGATING",
                        "assigned_reviewer_id": "vendor-agent-01"}).status_code == 422
    response = client.patch(url, headers=admin, json=update | {"status": "INVESTIGATING"})
    assert response.status_code == 200, response.text
    assert response.json()["assigned_reviewer_id"] == "auditor"
    assert client.patch(url, headers=admin, json=update | {"status": "INVESTIGATING"}).status_code == 409
    assert client.patch(url, headers=admin, json=update | {"expected_status": "INVESTIGATING",
                        "status": "INVESTIGATING", "assigned_reviewer_id": None}).status_code == 409
    assert client.patch(url, headers=admin, json={"expected_status": "INVESTIGATING", "status": "RESOLVED",
                        "reason": "Rollout verified"}).json()["resolution_notes"] == "Rollout verified"
    history = client.get(url + "/timeline", headers=finance).json()
    assert [event["status"] for event in history] == ["OPEN", "INVESTIGATING", "RESOLVED"]
    assert all(event["actor_id"] == "company-admin" for event in history)
    with sessions() as db:
        assert len(db.scalars(select(OutboxEvent).where(OutboxEvent.event_type.in_(
            ["INCIDENT_OPEN", "INCIDENT_UPDATE"]))).all()) == 3
    data = client.get(f"{ROOT}/dashboard/incidents?status=RESOLVED&limit=1", headers=admin).json()
    assert data["total"] == 1 and data["items"][0]["incident_id"] == incident["incident_id"]
    csv = client.get(f"{ROOT}/reports/incidents", headers=admin)
    assert csv.status_code == 200 and csv.headers["content-type"].startswith("text/csv")
    assert incident["incident_id"] in csv.text and "Rollout verified" not in csv.text
    assert client.get(f"{ROOT}/reports/incidents", headers=auth(tokens, "department-manager")).status_code == 403


def test_incident_creation_rolls_back_without_outbox(api):
    from sqlalchemy import select, text
    from backend.app.models import AuditEvent
    from backend.app.models.incidents import Incident

    client, tokens, sessions = api
    with sessions.begin() as db:
        source_id = db.scalar(select(AuditEvent.id).where(AuditEvent.tenant_id == TENANT_ID))
        db.execute(text("ALTER TABLE outbox_events ADD CONSTRAINT reject_incident CHECK (event_type <> 'INCIDENT_OPEN')"))
    response = client.post(f"{ROOT}/incidents", headers=auth(tokens, "company-admin"),
                           json={"source_event_id": str(source_id), "reason": "Inspect atomic audit recording"})
    assert response.status_code == 503
    with sessions() as db:
        assert db.scalar(select(Incident.incident_id)) is None
        assert db.scalar(select(AuditEvent.id).where(AuditEvent.action == "INCIDENT_OPEN")) is None


def test_review_queue_read_does_not_grant_decision_authority(api):
    from scripts.seed import seed_vendor_policy
    from test_vendors import SUPPLIER, propose

    client, tokens, _ = api
    admin = auth(tokens, "company-admin")
    with api[2].begin() as db:
        seed_vendor_policy(db)
    one = propose(api)
    two = propose(api, SUPPLIER | {"legal_name": "Fixture Parts", "registration_number": "FIXTURE-01", "gstin": None})
    response = client.get(f"{ROOT}/dashboard/reviews?kind=vendor&limit=1", headers=admin)
    assert response.status_code == 200, response.text
    queue = response.json()
    assert queue["total"] >= 1 and len(queue["items"]) == 1
    assert queue["items"][0]["entity_id"] in {one["vendor_id"], two["vendor_id"]}
    case_id = queue["items"][0]["case_id"]
    assert client.get(f"{ROOT}/dashboard/reviews/vendor/{case_id}", headers=admin).status_code == 200
    assert client.get(f"{ROOT}/vendor-review-cases/{case_id}", headers=admin).status_code == 403
    assert client.post(f"{ROOT}/vendor-review-cases/{case_id}/decision", headers=admin,
                       json={"decision": "APPROVE", "reason": "Attempt bypass"}).status_code == 403

    page = client.get(f"{ROOT}/dashboard/vendors?limit=1&status=PENDING_REVIEW", headers=admin).json()
    assert page["total"] == 1 and page["items"][0]["vendor_id"] == two["vendor_id"]
    assert page["items"][0]["open_review_case_id"] == case_id
    assert page["items"][0]["bank_status"] == "MISSING"
    assert page["items"][0]["duplicate_status"] == "REVIEW_REQUIRED"
    url = f"{ROOT}/dashboard/vendors/{two['vendor_id']}/screening"
    assert client.get(url, headers=admin).json()["matches"] is None
    assert client.get(url, headers=auth(tokens, "department-manager")).json()["matches"][0]["vendor_id"] == one["vendor_id"]
