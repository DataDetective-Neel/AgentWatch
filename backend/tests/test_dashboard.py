import csv
from datetime import UTC, datetime, timedelta
from io import StringIO
from uuid import uuid4

from backend.app.core.security import hash_token
from backend.app.models import AuditEvent, Tenant, User
from conftest import auth
from test_invoices import ROOT, procurement
from test_payments import payments, poll, prepare, propose_payment, review, schedule


def get(api, path, actor="auditor", **params):
    client, tokens, _ = api
    response = client.get(ROOT + path, headers=auth(tokens, actor), params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_dashboard_counts_real_gateway_outcomes_and_date_filters(api):
    now = datetime(2026, 6, 10, tzinfo=UTC)
    with api[2].begin() as db:
        for i, outcome in enumerate(("ALLOW", "HOLD", "REQUIRES_REVIEW", "REJECT")):
            db.add(AuditEvent(tenant_id="apex-manufacturing", agent_id="vendor-agent-01", action="VENDOR_VERIFY",
                              occurred_at=now + timedelta(hours=i), trace_id=uuid4().hex, outcome=outcome))
        db.add(AuditEvent(tenant_id="apex-manufacturing", agent_id="invoice-agent-01", action="INVOICE_VALIDATE",
                          occurred_at=now, trace_id=uuid4().hex, outcome="ALLOW"))

    summary = get(api, "/dashboard/summary", agent="vendor", start=now.isoformat(),
                  end=(now + timedelta(days=1)).isoformat())
    metrics = summary["metrics"]
    assert [metrics[key] for key in ("total_protected_actions", "allowed_actions", "held_actions",
                                    "rejected_actions", "pending_human_reviews", "open_incidents")] == [4, 1, 2, 1, 0, 0]
    assert summary["trend"] == [{"date": "2026-06-10", "allow": 1, "hold": 2, "reject": 1}]
    assert {event["decision"] for event in summary["recent"]} == {"HOLD", "REQUIRES_REVIEW", "REJECT"}
    assert get(api, "/dashboard/summary", agent="invoice-agent-01", start=now.isoformat())["metrics"][
        "total_protected_actions"] == 1
    client, tokens, _ = api
    assert client.get(ROOT + "/audit/events", headers=auth(tokens, "auditor"),
                      params={"start": "2026-06-10T12:00:00"}).status_code == 422


def test_audit_filters_order_pagination_and_tenant_isolation(api):
    now = datetime.now(UTC)
    first, second = sorted((uuid4(), uuid4()))
    trace, policy_version = uuid4().hex, None
    client, tokens, sessions = api
    other_token = "aw_user_" + uuid4().hex
    with sessions.begin() as db:
        db.add(Tenant(id="other-company", name="Other Company"))
        db.flush()
        db.add(User(tenant_id="other-company", id="other-user", token_hash=hash_token(other_token)))
        db.flush()
        for event_id in (first, second):
            db.add(AuditEvent(id=event_id, tenant_id="apex-manufacturing", actor_id="company-admin",
                              agent_id="vendor-agent-01", action="VENDOR_VERIFY", trace_id=trace,
                              occurred_at=now, outcome="ALLOW", policy_version_id=policy_version))
        db.add(AuditEvent(tenant_id="other-company", actor_id="other-user", action="VENDOR_VERIFY",
                          trace_id=trace, occurred_at=now, outcome="ALLOW"))

    params = {"actor": "company-admin", "agent": "vendor-agent-01", "action": "VENDOR_VERIFY", "decision": "ALLOW"}
    page = get(api, "/audit/events", limit=1, offset=1, **params)
    assert (page["total"], page["limit"], page["offset"], page["items"][0]["id"]) == (2, 1, 1, str(first))
    assert get(api, "/dashboard/activity", limit=1, **params)["items"][0]["id"] == str(second)
    assert get(api, f"/audit/events/{first}")["agent_kind"] == "vendor"
    assert [event["id"] for event in get(api, f"/audit/traces/{trace}")] == [str(first), str(second)]
    assert client.get(ROOT.replace("apex-manufacturing", "other-company") + "/audit/events",
                      headers=auth(tokens, "auditor")).status_code == 403
    assert client.get(ROOT + f"/audit/events/{first}",
                      headers={"Authorization": f"Bearer {other_token}"}).status_code == 403
    assert client.get(ROOT + "/audit/events").status_code == 401


def test_completed_payment_timeline_and_csv_use_persisted_events(payments):
    api, vendor, _, _, _ = payments
    invoice = prepare(payments, 85_000_000)
    payment = propose_payment(api, invoice)
    review(api, payment, "finance-manager")
    schedule(api, payment)
    poll(api)
    other_invoice = prepare(payments)
    other_payment = propose_payment(api, other_invoice)

    page = get(api, f"/audit/timeline/payment/{payment['payment_id']}")
    seq = {event["action"]: event for event in page["items"]}
    assert [event["occurred_at"] for event in page["items"]] == sorted(event["occurred_at"] for event in page["items"])
    assert seq["VENDOR_ACTIVATE"]["entity_id"] == vendor["vendor_id"]
    assert seq["INVOICE_VALIDATE"]["entity_id"] == invoice
    assert seq["PAYMENT_REVIEW"]["status"] == "APPROVED"
    assert seq["PAYMENT_SIMULATE"]["status"] == "PAID"
    assert seq["PAYMENT_SIMULATE"]["transitions"] == ["PAID"]
    assert other_payment["payment_id"] not in {e["entity_id"] for e in page["items"]}
    assert other_invoice not in {e["entity_id"] for e in page["items"]}
    assert "account_ref_id" not in str(page) and "evidence_refs" not in str(page)
    assert "Reviewed payment evidence" not in str(page)
    metrics = get(api, "/dashboard/summary")["metrics"]
    assert metrics["verified_vendors"] == 1 and metrics["validated_invoices"] == 2
    assert metrics["simulated_payments_completed"] == 1

    client, tokens, _ = api
    report = client.get(ROOT + "/reports/payment-execution", headers=auth(tokens, "auditor"),
                        params={"entity_id": payment["payment_id"]})
    assert report.status_code == 200 and report.headers["Content-Type"].startswith("text/csv")
    rows = list(csv.DictReader(StringIO(report.text)))
    assert {row["action"] for row in rows} == {"PAYMENT_SCHEDULE_REQUEST", "PAYMENT_CLAIM", "PAYMENT_SIMULATE"}
    assert next(row for row in rows if row["action"] == "PAYMENT_SIMULATE")["status"] == "PAID"
    assert "account_ref_id" not in report.text and "operation_key" not in report.text


def test_department_audit_and_reports_share_payment_visibility(payments):
    api = payments[0]
    material = propose_payment(api, prepare(payments, 10_000_000, category="materials"))
    other = propose_payment(api, prepare(payments, 10_000_000, category="services"))
    params = {"agent": "payment", "action": "PAYMENT_PROPOSE"}
    assert get(api, "/audit/events", **params)["total"] == 2
    filtered = get(api, "/audit/events", "department-manager", **params)["items"]
    assert [event["entity_id"] for event in filtered] == [material["payment_id"]]
    assert filtered[0]["evidence_ids"] == []
    client, tokens, _ = api
    department = auth(tokens, "department-manager")
    assert client.get(ROOT + f"/audit/traces/{other['trace_id']}", headers=department).status_code == 404
    assert client.get(ROOT + f"/audit/timeline/payment/{other['payment_id']}", headers=department).status_code == 404
    assert client.get(ROOT + "/reports/audit", headers=auth(tokens, "payment-agent-01")).status_code == 403
    report = client.get(ROOT + "/reports/payment-approval", headers=department)
    assert material["payment_id"] in report.text and other["payment_id"] not in report.text
    assert get(api, "/dashboard/summary", "department-manager", agent="payment")["metrics"][
        "pending_human_reviews"] == 1
