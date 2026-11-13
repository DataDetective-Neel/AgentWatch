from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from backend.app.core.config import Settings
from backend.app.main import create_app
from scripts.seed import seed_apex

from conftest import auth


TENANT = "/api/v1/tenants/apex-manufacturing"
POLICIES = f"{TENANT}/policies"
HISTORY = f"{POLICIES}/payment/versions"
EVALUATE = "/api/v1/payments/evaluate"
PAYMENT = {
    "tenant_id": "apex-manufacturing",
    "action": "PAYMENT_SCHEDULE",
    "amount": "850000.00",
    "currency": "INR",
    "agent_id": "payment-agent-01",
}
DRAFT = {
    "configuration": {
        "currency": "INR",
        "automatic_max_minor": 10_000_000,
        "department_manager_max_minor": 90_000_000,
        "finance_manager_max_minor": 200_000_000,
        "mandatory_controls": ["invoice_verified"],
    },
}


def test_seed_is_repeatable_and_company_is_available(api):
    client, tokens, sessions = api
    with sessions.begin() as session:
        assert seed_apex(session) == {}
        assert session.scalar(text("SELECT count(*) FROM agent_identities")) == 3
        assert session.scalar(text("SELECT count(*) FROM roles")) == 6
        assert session.scalar(text("SELECT count(*) FROM policy_versions")) == 1
        assert session.scalar(text("SELECT count(*) FROM audit_events")) == 2
    headers = auth(tokens, "auditor")
    assert client.get("/api/v1/health/live").status_code == 200
    assert client.get("/api/v1/health/ready").status_code == 200
    assert client.get("/openapi.json").status_code == 200
    company = client.get(f"{TENANT}/company", headers=headers).json()
    assert company["name"] == "Apex Manufacturing Pvt. Ltd."
    assert client.get(POLICIES, headers=headers).json()[0]["active_version"]["version"] == 1


def test_evaluation_reports_amount_and_authenticated_reviewer_roles(api):
    client, tokens, _ = api
    result = client.post(EVALUATE, json=PAYMENT, headers=auth(tokens, "payment-agent-01"))
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["decision"] == "REQUIRES_APPROVAL"
    assert body["required_roles"] == ["FINANCE_MANAGER"]
    assert body["caller_approval_roles"] == []
    assert body["policy_version"] == 1
    assert body["policy_version_id"]
    assert body["execution_authorized"] is False
    reviewer = client.post(EVALUATE, json=PAYMENT, headers=auth(tokens, "finance-manager"))
    assert reviewer.json()["caller_approval_roles"] == ["FINANCE_MANAGER"]
    low = client.post(EVALUATE, json=PAYMENT | {"amount": "30000"},
                      headers=auth(tokens, "payment-agent-01")).json()
    assert low["decision"] == "NO_AMOUNT_APPROVAL_REQUIRED"
    assert low["required_roles"] == []
    assert low["mandatory_controls"]
    assert low["execution_authorized"] is False


def test_missing_or_invalid_active_policy_fails_closed(api):
    client, tokens, sessions = api
    headers = auth(tokens, "payment-agent-01")
    with sessions.begin() as session:
        session.execute(text("UPDATE policy_versions SET configuration = '{}'::jsonb"))
    assert client.post(EVALUATE, json=PAYMENT, headers=headers).status_code == 503
    with sessions.begin() as session:
        session.execute(text(
            "UPDATE policy_versions SET status = 'retired', retired_at = clock_timestamp()"
        ))
    assert client.post(EVALUATE, json=PAYMENT, headers=headers).status_code == 503


def test_invalid_payment_fields_are_rejected_without_echoing_submitted_values(api):
    client, tokens, _ = api
    response = client.post(EVALUATE, json=PAYMENT | {"amount": "invalid-sensitive-input"},
                           headers=auth(tokens, "payment-agent-01"))
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "amount"]
    assert "invalid-sensitive-input" not in response.text


def test_policy_writes_require_an_authenticated_company_admin(api):
    client, tokens, _ = api
    forged = {"X-User": "company-admin", "X-Role": "COMPANY_ADMIN"}
    assert client.post(HISTORY, json=DRAFT, headers=forged).status_code == 401
    assert client.post(HISTORY, json=DRAFT,
                       headers={"Authorization": "Bearer wrong-token"}).status_code == 401
    for name in ("auditor", "finance-manager", "payment-agent-01"):
        headers = auth(tokens, name) | forged
        assert client.post(HISTORY, json=DRAFT, headers=headers).status_code == 403
        assert client.post(f"{HISTORY}/1/activate", headers=headers).status_code == 403


def test_development_tokens_are_disabled_outside_development(api, database):
    _, tokens, _ = api
    url, _ = database
    with TestClient(create_app(Settings(database_url=url, app_env="production"))) as client:
        assert client.get(f"{TENANT}/company",
                          headers=auth(tokens, "company-admin")).status_code == 401


def test_tenant_and_agent_identity_cannot_be_overridden(api):
    client, tokens, sessions = api
    with sessions.begin() as session:
        session.execute(text("INSERT INTO tenants (id, name) VALUES ('other-company', 'Other')"))
        session.execute(text(
            "INSERT INTO agent_identities (tenant_id, id, kind, token_hash) "
            "VALUES ('other-company', 'other-agent-01', 'payment', :digest)"
        ), {"digest": "a" * 64})

    admin = auth(tokens, "company-admin")
    payment_agent = auth(tokens, "payment-agent-01")
    for suffix in ("company", "policies", "policies/payment/versions"):
        assert client.get(f"/api/v1/tenants/other-company/{suffix}",
                          headers=admin).status_code == 403
    assert client.post("/api/v1/tenants/other-company/policies/payment/versions",
                       json=DRAFT, headers=admin).status_code == 403
    assert client.post(EVALUATE, json=PAYMENT | {"tenant_id": "other-company"},
                       headers=payment_agent).status_code == 403
    assert client.post(EVALUATE, json=PAYMENT | {"agent_id": "other-agent-01"},
                       headers=admin).status_code == 404
    assert client.post(EVALUATE, json=PAYMENT | {"agent_id": "other-agent-01"},
                       headers=payment_agent).status_code == 403
    assert client.post(EVALUATE, json=PAYMENT | {"agent_id": "vendor-agent-01"},
                       headers=auth(tokens, "vendor-agent-01")).status_code == 403


def test_activation_preserves_history_and_changes_evaluation(api):
    client, tokens, _ = api
    headers = auth(tokens, "company-admin")
    payment_agent = auth(tokens, "payment-agent-01")
    draft = client.post(HISTORY, json=DRAFT, headers=headers)
    assert draft.status_code == 201, draft.text
    assert draft.json()["status"] == "draft"
    assert client.post(EVALUATE, json=PAYMENT, headers=payment_agent).json()["policy_version"] == 1
    activated = client.post(f"{HISTORY}/2/activate", headers=headers)
    assert activated.status_code == 200, activated.text
    assert activated.json()["id"] == draft.json()["id"]
    evaluation = client.post(EVALUATE, json=PAYMENT, headers=payment_agent).json()
    assert evaluation["required_roles"] == ["DEPARTMENT_MANAGER"]
    assert evaluation["policy_version"] == 2
    assert evaluation["policy_version_id"] == activated.json()["id"]

    history = client.get(HISTORY, headers=auth(tokens, "auditor")).json()
    assert [(item["version"], item["status"]) for item in history] == [(2, "active"), (1, "retired")]
    assert history[1]["retired_at"] == history[0]["effective_at"]
    assert history[1]["configuration"]["automatic_max_minor"] == 5_000_000
    assert client.post(f"{HISTORY}/1/activate", headers=headers).status_code == 409


def test_future_draft_cannot_be_activated_early(api):
    client, tokens, _ = api
    headers = auth(tokens, "company-admin")
    future = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    assert client.post(HISTORY, json=DRAFT | {"effective_at": future},
                       headers=headers).status_code == 201
    assert client.post(f"{HISTORY}/2/activate", headers=headers).status_code == 409


def test_database_rejects_a_second_active_version(api):
    client, tokens, sessions = api
    assert client.post(HISTORY, json=DRAFT, headers=auth(tokens, "company-admin")).status_code == 201
    with pytest.raises(IntegrityError) as error, sessions.begin() as session:
        session.execute(text("UPDATE policy_versions SET status = 'active' WHERE version = 2"))
    assert error.value.orig.diag.constraint_name == "uq_policy_version_active"


def test_concurrent_drafts_and_activation_retries_are_consistent(api):
    client, tokens, sessions = api
    headers = auth(tokens, "company-admin")
    with ThreadPoolExecutor(max_workers=2) as executor:
        drafts = list(executor.map(lambda _: client.post(HISTORY, json=DRAFT, headers=headers),
                                   range(2)))
        assert [draft.status_code for draft in drafts] == [201, 201]
        assert sorted(draft.json()["version"] for draft in drafts) == [2, 3]
        activations = list(executor.map(lambda _: client.post(f"{HISTORY}/3/activate",
                                                              headers=headers), range(2)))
        assert [result.status_code for result in activations] == [200, 200]
    assert client.post(f"{HISTORY}/2/activate", headers=headers).status_code == 409
    with sessions.begin() as session:
        assert session.scalar(text("SELECT count(*) FROM policy_versions WHERE status = 'active'")) == 1
        assert session.scalar(text(
            "SELECT count(*) FROM audit_events WHERE action = 'POLICY_VERSION_ACTIVATED'"
        )) == 2


def test_audit_and_outbox_commit_together_and_roll_back_on_insert_failure(api):
    client, tokens, sessions = api
    headers = auth(tokens, "company-admin")
    draft = client.post(HISTORY, json=DRAFT, headers=headers)
    assert draft.status_code == 201
    trace_id = draft.headers["X-Trace-ID"]

    with sessions.begin() as session:
        row = session.execute(text(
            "SELECT a.tenant_id, a.actor_id, a.action, a.outcome, a.occurred_at, o.payload "
            "FROM audit_events a JOIN outbox_events o ON o.event_id = a.id "
            "WHERE a.trace_id = :trace_id"
        ), {"trace_id": trace_id}).one()
        assert tuple(row[:4]) == (
            "apex-manufacturing", "company-admin", "POLICY_DRAFT_CREATED", "SUCCEEDED"
        )
        assert row.occurred_at is not None
        assert row.payload["trace_id"] == trace_id
        assert row.payload["policy_version_id"] == draft.json()["id"]
        session.execute(text(
            "ALTER TABLE outbox_events ADD CONSTRAINT reject_new_events CHECK (false) NOT VALID"
        ))

    assert client.post(HISTORY, json=DRAFT, headers=headers).status_code == 503
    assert client.post(f"{HISTORY}/2/activate", headers=headers).status_code == 503

    with sessions.begin() as session:
        versions = session.execute(text(
            "SELECT version, status FROM policy_versions ORDER BY version"
        )).all()
        assert versions == [(1, "active"), (2, "draft")]
        assert session.scalar(text("SELECT count(*) FROM audit_events")) == 3
        assert session.scalar(text("SELECT count(*) FROM outbox_events")) == 3
