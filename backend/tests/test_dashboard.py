import csv
from datetime import UTC, datetime, timedelta
from io import StringIO
from uuid import uuid4

from backend.app.core.security import hash_token
from backend.app.models import AuditEvent, Role, Tenant, User, UserRole
from conftest import auth
from test_invoices import ROOT, invoice, order, procurement, submit, validate
from test_payments import payments, poll, prepare, propose_payment, review, schedule


def get(api, path, actor="auditor", **params):
    client, tokens, _ = api
    response = client.get(ROOT + path, headers=auth(tokens, actor), params=params)
    assert response.status_code == 200, response.text
    return response.json()


def additional_invoice(payments, *, category="materials"):
    new_setup = (*payments[:4], payments[4] | {"po_number": "PO-002", "category": category})
    order(new_setup)
    invoice_id = submit(payments[0], invoice(new_setup, number="INV-002"))["invoice_id"]
    assert validate(payments[0], invoice_id)["invoice_status"] == "VALIDATED"
    return invoice_id


def test_dashboard_counts_real_gateway_outcomes_and_date_filters(api):
    now = datetime(2026, 6, 9, 18, 30, tzinfo=UTC)
    with api[2].begin() as db:
        for i, outcome in enumerate(("ALLOW", "HOLD", "REQUIRES_REVIEW", "REJECT")):
            db.add(AuditEvent(tenant_id="apex-manufacturing", agent_id="vendor-agent-01", action="VENDOR_VERIFY",
                              occurred_at=now + timedelta(hours=i), trace_id=uuid4().hex, outcome=outcome))
        db.add(AuditEvent(tenant_id="apex-manufacturing", agent_id="invoice-agent-01", action="INVOICE_VALIDATE",
                          occurred_at=now, trace_id=uuid4().hex, outcome="ALLOW"))
        db.add(AuditEvent(tenant_id="apex-manufacturing", agent_id="vendor-agent-01", action="VENDOR_VERIFY",
                          occurred_at=now + timedelta(days=1), trace_id=uuid4().hex, outcome="ALLOW"))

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
    other_id = uuid4()
    trace = uuid4().hex
    client, tokens, sessions = api
    other_token = "aw_user_" + uuid4().hex
    with sessions.begin() as db:
        db.add(Tenant(id="other-company", name="Other Company"))
        db.flush()
        db.add(User(tenant_id="other-company", id="other-user", token_hash=hash_token(other_token)))
        db.add(Role(tenant_id="other-company", name="AUDITOR"))
        db.flush()
        db.add(UserRole(tenant_id="other-company", user_id="other-user", role_name="AUDITOR"))
        for event_id in (first, second):
            db.add(AuditEvent(id=event_id, tenant_id="apex-manufacturing", actor_id="company-admin",
                              agent_id="vendor-agent-01", action="VENDOR_VERIFY", trace_id=trace,
                              occurred_at=now, outcome="ALLOW"))
        db.add(AuditEvent(id=other_id, tenant_id="other-company", actor_id="other-user", action="VENDOR_VERIFY",
                          trace_id=trace, occurred_at=now, outcome="ALLOW"))

    params = {"actor": "company-admin", "agent": "vendor-agent-01", "action": "VENDOR_VERIFY", "decision": "ALLOW"}
    page = get(api, "/audit/events", limit=1, offset=1, **params)
    assert (page["total"], page["limit"], page["offset"], page["items"][0]["id"]) == (2, 1, 1, str(first))
    assert get(api, "/dashboard/activity", limit=1, **params)["items"][0]["id"] == str(second)
    assert get(api, f"/audit/events/{first}")["agent_kind"] == "vendor"
    assert [event["id"] for event in get(api, f"/audit/traces/{trace}")] == [str(first), str(second)]
    other_root = ROOT.replace("apex-manufacturing", "other-company")
    other_headers = {"Authorization": f"Bearer {other_token}"}
    assert client.get(other_root + "/audit/events", headers=auth(tokens, "auditor")).status_code == 403
    assert client.get(ROOT + f"/audit/events/{first}", headers=other_headers).status_code == 403
    assert client.get(other_root + f"/audit/events/{first}", headers=other_headers).status_code == 404
    assert client.get(ROOT + f"/audit/events/{other_id}", headers=auth(tokens, "auditor")).status_code == 404
    assert client.get(other_root + f"/audit/events/{other_id}", headers=other_headers).status_code == 200
    assert client.get(ROOT + "/audit/events").status_code == 401


def test_policy_audit_is_filterable_and_csv_is_formula_safe(api):
    client, tokens, sessions = api
    events = get(api, "/audit/events", action="POLICY_VERSION_ACTIVATED")["items"]
    assert len(events) == 1 and events[0]["policy_version"] == 1
    version_id = events[0]["policy_version_id"]
    policy_events = get(api, "/audit/events", policy_version_id=version_id)["items"]
    assert {event["action"] for event in policy_events} == {"POLICY_VERSION_ACTIVATED", "POLICY_DRAFT_CREATED"}
    assert get(api, "/dashboard/activity", policy_version_id=version_id)["total"] == 0

    trace = uuid4().hex
    with sessions.begin() as db:
        db.add(AuditEvent(tenant_id="apex-manufacturing", agent_id="vendor-agent-01", action="VENDOR_VERIFY",
                          occurred_at=datetime.now(UTC), trace_id=trace, outcome="HOLD", details={
                              "result": {"reason": "=1+1", "evidence_refs": ["private-document-reference"]},
                              "actor_reason": "private review note",
                          }))
    report = client.get(ROOT + "/reports/audit", headers=auth(tokens, "auditor"), params={"trace_id": trace})
    rows = list(csv.DictReader(StringIO(report.text)))
    assert [row["reason"] for row in rows] == ["'=1+1"]
    assert "private-document-reference" not in report.text and "private review note" not in report.text


def test_summary_counts_only_open_incidents_in_the_selected_agent_domain(api):
    client, tokens, sessions = api
    source_id = uuid4()
    with sessions.begin() as db:
        db.add(AuditEvent(id=source_id, tenant_id="apex-manufacturing", agent_id="vendor-agent-01",
                          action="VENDOR_VERIFY", occurred_at=datetime.now(UTC), trace_id=uuid4().hex,
                          outcome="REJECT"))
    headers = auth(tokens, "auditor")
    opened = client.post(ROOT + "/incidents", headers=headers,
                         json={"source_event_id": str(source_id), "reason": "Review supplier controls"})
    assert opened.status_code == 201, opened.text
    incident_id = opened.json()["incident_id"]
    summary = get(api, "/dashboard/summary", agent="vendor")
    assert summary["metrics"]["open_incidents"] == 1
    assert summary["metrics"]["total_protected_actions"] == 1
    assert summary["severities"] == [{"label": "HIGH", "count": 1}]
    assert get(api, "/dashboard/summary", agent="invoice")["metrics"]["open_incidents"] == 0
    assert get(api, "/dashboard/summary", "department-manager")["metrics"]["open_incidents"] == 0
    assert get(api, "/audit/events", entity_id=incident_id)["items"][0]["entity_type"] == "incident"
    path = ROOT + f"/incidents/{incident_id}"
    for previous, status in (("OPEN", "INVESTIGATING"), ("INVESTIGATING", "RESOLVED")):
        changed = client.patch(path, headers=headers, json={
            "expected_status": previous, "status": status, "reason": "Supplier controls reviewed",
        })
        assert changed.status_code == 200, changed.text
    assert get(api, "/dashboard/summary")["metrics"]["open_incidents"] == 0


def test_completed_payment_timeline_and_csv_use_persisted_events(payments):
    api, vendor, _, _, _ = payments
    invoice = prepare(payments, 85_000_000)
    payment = propose_payment(api, invoice)
    review(api, payment, "finance-manager")
    schedule(api, payment)
    poll(api)
    other_invoice = additional_invoice(payments)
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
    other = propose_payment(api, additional_invoice(payments, category="services"))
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
    verifier = auth(tokens, "payment-bank-verifier")
    assert client.get(ROOT + "/reports/payment-approval", headers=verifier).status_code == 403
    assert client.get(ROOT + "/reports/vendor-verification", headers=verifier).status_code == 200
    report = client.get(ROOT + "/reports/payment-approval", headers=department)
    assert material["payment_id"] in report.text and other["payment_id"] not in report.text
    assert get(api, "/dashboard/summary", "department-manager", agent="payment")["metrics"][
        "pending_human_reviews"] == 1
