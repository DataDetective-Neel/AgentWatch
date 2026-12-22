"""Who can read what. One GET per route for every seeded identity, compared with a written-down table.

A new route that forgets its role check, or a changed check, moves a number in this table and fails the test.
Update the table on purpose, in the same change, when access is meant to move.
"""
import re
from uuid import uuid4

import pytest

from test_invoices import ROOT

IDENTITIES = (
    "anonymous", "company-admin", "department-manager", "finance-manager", "cfo", "auditor",
    "vendor-agent-01", "invoice-agent-01", "payment-agent-01",
)
OPEN_ROUTES = {"/api/v1/health/live", "/api/v1/health/ready"}

# status for each identity, in the order of IDENTITIES, for a GET with ids that do not exist
EXPECTED = {
    "/api/v1/health/live": (200, 200, 200, 200, 200, 200, 200, 200, 200),
    "/api/v1/health/ready": (200, 200, 200, 200, 200, 200, 200, 200, 200),
    "/api/v1/session": (401, 200, 200, 200, 200, 200, 403, 403, 403),
    "/api/v1/tenants/{tenant_id}/audit/events": (401, 200, 200, 200, 200, 200, 403, 403, 403),
    "/api/v1/tenants/{tenant_id}/audit/events/{event_id}": (401, 404, 404, 404, 404, 404, 403, 403, 403),
    "/api/v1/tenants/{tenant_id}/audit/timeline/{kind}/{entity_id}": (401, 422, 422, 422, 422, 422, 403, 403, 403),
    "/api/v1/tenants/{tenant_id}/audit/traces/{trace_id}": (401, 422, 422, 422, 422, 422, 403, 403, 403),
    "/api/v1/tenants/{tenant_id}/company": (401, 200, 200, 200, 200, 200, 200, 200, 200),
    "/api/v1/tenants/{tenant_id}/dashboard/activity": (401, 200, 200, 200, 200, 200, 403, 403, 403),
    "/api/v1/tenants/{tenant_id}/dashboard/incidents": (401, 200, 403, 200, 200, 200, 403, 403, 403),
    "/api/v1/tenants/{tenant_id}/dashboard/reviews": (401, 200, 403, 200, 200, 200, 403, 403, 403),
    "/api/v1/tenants/{tenant_id}/dashboard/reviews/{kind}/{case_id}": (401, 422, 422, 422, 422, 422, 422, 422, 422),
    "/api/v1/tenants/{tenant_id}/dashboard/summary": (401, 200, 200, 200, 200, 200, 403, 403, 403),
    "/api/v1/tenants/{tenant_id}/dashboard/vendors": (401, 200, 200, 200, 200, 200, 403, 403, 403),
    "/api/v1/tenants/{tenant_id}/dashboard/vendors/{vendor_id}/screening": (401, 404, 404, 404, 404, 404, 403, 403, 403),
    "/api/v1/tenants/{tenant_id}/goods-receipts/{receipt_id}": (401, 404, 404, 404, 404, 404, 403, 404, 403),
    "/api/v1/tenants/{tenant_id}/incidents/{incident_id}": (401, 404, 403, 404, 404, 404, 403, 403, 403),
    "/api/v1/tenants/{tenant_id}/incidents/{incident_id}/timeline": (401, 404, 403, 404, 404, 404, 403, 403, 403),
    "/api/v1/tenants/{tenant_id}/invoice-review-cases": (401, 403, 403, 403, 403, 403, 403, 403, 403),
    "/api/v1/tenants/{tenant_id}/invoice-review-cases/{case_id}": (401, 403, 403, 403, 403, 403, 403, 403, 403),
    "/api/v1/tenants/{tenant_id}/invoices": (401, 200, 200, 200, 200, 200, 403, 200, 403),
    "/api/v1/tenants/{tenant_id}/invoices/{invoice_id}": (401, 404, 404, 404, 404, 404, 403, 404, 403),
    "/api/v1/tenants/{tenant_id}/invoices/{invoice_id}/documents/{digest}": (401, 403, 403, 403, 403, 403, 403, 403, 403),
    "/api/v1/tenants/{tenant_id}/invoices/{invoice_id}/duplicate-candidates": (401, 404, 404, 404, 404, 404, 403, 404, 403),
    "/api/v1/tenants/{tenant_id}/invoices/{invoice_id}/extraction": (401, 404, 404, 404, 404, 404, 403, 404, 403),
    "/api/v1/tenants/{tenant_id}/invoices/{invoice_id}/validated": (401, 404, 404, 404, 404, 404, 403, 404, 404),
    "/api/v1/tenants/{tenant_id}/invoices/{invoice_id}/validation-history": (401, 404, 404, 404, 404, 404, 403, 404, 403),
    "/api/v1/tenants/{tenant_id}/payment-approval-tasks": (401, 403, 200, 200, 200, 403, 403, 403, 403),
    "/api/v1/tenants/{tenant_id}/payments": (401, 200, 200, 200, 200, 200, 403, 403, 200),
    "/api/v1/tenants/{tenant_id}/payments/{payment_id}": (401, 404, 404, 404, 404, 404, 403, 403, 404),
    "/api/v1/tenants/{tenant_id}/payments/{payment_id}/approval-requirements": (401, 404, 404, 404, 404, 404, 403, 403, 404),
    "/api/v1/tenants/{tenant_id}/payments/{payment_id}/attempts": (401, 404, 404, 404, 404, 404, 403, 403, 404),
    "/api/v1/tenants/{tenant_id}/payments/{payment_id}/execution": (401, 404, 404, 404, 404, 404, 403, 403, 404),
    "/api/v1/tenants/{tenant_id}/payments/{payment_id}/reconciliation": (401, 404, 404, 404, 404, 404, 403, 403, 404),
    "/api/v1/tenants/{tenant_id}/policies": (401, 200, 200, 200, 200, 200, 200, 200, 200),
    "/api/v1/tenants/{tenant_id}/policies/{policy_type}/versions": (401, 422, 422, 422, 422, 422, 422, 422, 422),
    "/api/v1/tenants/{tenant_id}/purchase-orders/{po_id}": (401, 404, 404, 404, 404, 404, 403, 404, 403),
    "/api/v1/tenants/{tenant_id}/reports/incidents": (401, 200, 403, 200, 200, 200, 403, 403, 403),
    "/api/v1/tenants/{tenant_id}/reports/{report}": (401, 422, 422, 422, 422, 422, 403, 403, 403),
    "/api/v1/tenants/{tenant_id}/risk/findings": (401, 200, 403, 200, 200, 200, 403, 403, 403),
    "/api/v1/tenants/{tenant_id}/risk/findings/{finding_id}": (401, 404, 403, 404, 404, 404, 403, 403, 403),
    "/api/v1/tenants/{tenant_id}/risk/pipeline": (401, 200, 403, 200, 200, 200, 403, 403, 403),
    "/api/v1/tenants/{tenant_id}/risk/summary": (401, 200, 403, 200, 200, 200, 403, 403, 403),
    "/api/v1/tenants/{tenant_id}/vendor-review-cases": (401, 403, 403, 403, 403, 403, 403, 403, 403),
    "/api/v1/tenants/{tenant_id}/vendor-review-cases/{case_id}": (401, 403, 403, 403, 403, 403, 403, 403, 403),
    "/api/v1/tenants/{tenant_id}/vendors": (401, 200, 200, 200, 200, 200, 200, 200, 200),
    "/api/v1/tenants/{tenant_id}/vendors/{vendor_id}": (401, 404, 404, 404, 404, 404, 404, 404, 404),
    "/api/v1/tenants/{tenant_id}/vendors/{vendor_id}/evidence": (401, 403, 403, 403, 403, 403, 403, 403, 403),
}


def fill(path: str) -> str:
    path = path.replace("{tenant_id}", ROOT.rsplit("/", 1)[-1])
    return re.sub(r"\{\w+\}", lambda _: str(uuid4()), path)


def get_routes(client):
    paths = client.get("/openapi.json").json()["paths"]
    return sorted(path for path, ops in paths.items() if "get" in ops)


def test_every_route_is_in_the_table(api):
    client, _, _ = api
    routes = {path.replace(ROOT.rsplit("/", 1)[-1], "{tenant_id}") for path in get_routes(client)}
    assert routes == set(EXPECTED), sorted(routes ^ set(EXPECTED))


def test_only_health_routes_are_open(api):
    client, _, _ = api
    paths = client.get("/openapi.json").json()["paths"]
    open_ops = [path for path, ops in paths.items() for op in ops.values() if not op.get("security")]
    assert set(open_ops) <= OPEN_ROUTES, sorted(set(open_ops) - OPEN_ROUTES)


@pytest.mark.parametrize("path", sorted(EXPECTED))
def test_read_access_matrix(api, path):
    client, tokens, _ = api
    url = fill(path)
    got = []
    for who in IDENTITIES:
        headers = {} if who == "anonymous" else {"Authorization": f"Bearer {tokens[who]}"}
        got.append(client.get(url, headers=headers).status_code)
    assert tuple(got) == EXPECTED[path], dict(zip(IDENTITIES, got))
