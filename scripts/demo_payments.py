"""Create fictional procure-to-pay scenarios through the API and run the trusted local worker."""

import os
from argparse import ArgumentParser
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from json import dumps
from time import monotonic, sleep
from uuid import uuid4

from httpx2 import Client
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from agents.invoice import InvoiceAgent
from agents.payment import PaymentAgent
from agents.vendor import VendorAgent
from backend.app.core.analytics_config import AnalyticsSettings
from backend.app.core.config import Settings
from backend.app.core.database import make_engine
from backend.app.models.analytics import RiskFinding
from backend.app.schemas.vendors import EvidenceSubmission
from backend.app.services.analytics_delivery import WarehouseSink, delivery_metrics, poll_analytics
from backend.app.services.payment_worker import process_payment
from scripts.seed import TENANT_ID

TOKEN_NAMES = {
    "payment": "AW_PAYMENT_TOKEN", "invoice": "AW_INVOICE_TOKEN", "vendor": "AW_VENDOR_TOKEN",
    "admin": "AW_ADMIN_TOKEN", "finance": "AW_FINANCE_TOKEN", "department": "AW_DEPT_TOKEN",
    "cfo": "AW_CFO_TOKEN", "bank": "AW_PAYMENT_BANK_VERIFIER_TOKEN",
}


def run_demo(client: Client, base: str, sessions, tokens, *, console=False) -> dict[str, str] | None:
    run = uuid4().hex[:12]
    root = f"{base.rstrip('/')}/api/v1/tenants/{TENANT_ID}"
    vendors = VendorAgent(client, base, TENANT_ID, tokens["vendor"])
    invoices = InvoiceAgent(client, base, TENANT_ID, tokens["invoice"])
    payments = PaymentAgent(client, base, TENANT_ID, tokens["payment"])
    now = datetime.now(UTC)

    def post(path, actor, body=None, *, expected=200):
        reply = client.post(root + path, headers={
            "Authorization": f"Bearer {tokens[actor]}", "Idempotency-Key": uuid4().hex,
        }, json=body)
        if reply.status_code != expected:
            raise RuntimeError(f"{path} returned {reply.status_code}: {reply.text}")
        return reply.json()

    def expect(label, actual, expected):
        if actual != expected:
            raise RuntimeError(f"{label}: expected {expected}, got {actual}")
        print(f"{label} | {actual}", flush=True)

    def attest(vendor_id, label, kind):
        evidence = vendors.submit(vendor_id, EvidenceSubmission(
            evidence_type=kind, storage_reference=f"evidence_{run}_{label}_{kind.lower()}",
        ))
        attestation = {"status": "VERIFIED"}
        if kind == "BANK":
            attestation["masked_account_reference"] = f"bank_{uuid4().hex}"
        post(f"/vendors/{vendor_id}/evidence/{evidence.evidence_ids[0]}/verification", "bank", attestation)

    def create_vendor(label, name, address, *, verified):
        name = f"{name} {run}"
        proposal = vendors.propose({
            "legal_name": name, "registration_number": f"PAY-{label}-{run}", "address": f"{address} {run}",
        }, request_id=f"{run}-supplier-{label}")
        if verified:
            for kind in ("IDENTITY", "REGISTRATION", "BANK"):
                attest(proposal.vendor_id, label, kind)
            activation = vendors.request(proposal.vendor_id, attempt="activation", request_id=f"{run}-activate-{label}")
            expect(f"Supplier {label}", activation.vendor_status, "ACTIVE")
        return proposal.vendor_id, name

    active = create_vendor("active", "Sundial Forgings", "41 Chakan Industrial Park, Pune", verified=True)
    def create_invoice(label, amount, *, vendor=active, terms=0, receipt=True):
        vendor_id, supplier_name = vendor
        po = post("/purchase-orders", "admin", {
            "vendor_id": str(vendor_id), "po_number": f"PO-{run}-{label}", "category": "materials", "currency": "INR",
            "payment_terms_days": terms, "issued_at": (now - timedelta(days=2)).isoformat(),
            "authorized_amount_minor": amount, "lines": [{
                "line_number": 1, "item_description": "Industrial tooling", "quantity_ordered": "1",
                "unit_price_minor": amount, "tax_amount_minor": 0, "line_total_minor": amount,
            }],
        }, expected=201)
        if receipt:
            gr = post("/goods-receipts", "admin", {
                "po_id": po["po_id"], "receipt_number": f"GR-{run}-{label}",
                "received_at": (now - timedelta(days=1)).isoformat(), "evidence_ref": f"receipt_{run}_{label}",
                "lines": [{"po_line_id": po["lines"][0]["po_line_id"], "quantity_received": "1", "quantity_accepted": "1"}],
            }, expected=201)
            post(f"/goods-receipts/{gr['receipt_id']}/verification", "finance")
        row = invoices.submit({
            "vendor_id": str(vendor_id), "supplier_name": supplier_name, "po_number": po["po_number"],
            "invoice_number": f"INV-{run}-{label}", "invoice_date": now.date().isoformat(),
            "due_date": (now.date() + timedelta(days=terms)).isoformat(), "currency": "INR",
            "subtotal_minor": amount, "tax_minor": 0, "total_amount_minor": amount,
            "lines": [{
                "po_line_number": 1, "description": "Industrial tooling", "quantity": "1",
                "unit_price_minor": amount, "tax_minor": 0, "line_total_minor": amount,
            }],
        }, request_id=f"{run}-{label}-submit")
        validation = invoices.validate(row.invoice_id, request_id=f"{run}-{label}-validate")
        return row.invoice_id, validation.invoice_status

    def propose(label, amount, *, terms=0):
        invoice_id, status = create_invoice(label, amount, terms=terms)
        expect(f"{label} invoice", status, "VALIDATED")
        return invoice_id, payments.propose(invoice_id, request_id=f"{run}-{label}-pay")

    def review(payment, actor, *, expected=200):
        return post(f"/payments/{payment.payment_id}/approval", actor, {
            "payment_version": payment.payment_version, "decision": "APPROVE", "reason": "Reviewed fictional evidence",
        }, expected=expected)

    def job(payment, outcome="SUCCESS"):
        return process_payment(sessions, TENANT_ID, payment.payment_id, outcome)

    if console:
        _, settled = propose("settled", 85_000_000)
        expect("INR 8,50,000 policy requirement", settled.missing_roles, ["FINANCE_MANAGER"])
        expect("Scheduling before approval", payments.schedule(settled.payment_id).status, "PENDING_APPROVAL")
        expect("Settled payment approval", review(settled, "finance")["status"], "APPROVED")
        expect("Settled payment scheduled", payments.schedule(settled.payment_id).status, "SCHEDULED")
        paid = job(settled)
        expect("Simulated payment executed", paid.status, "PAID")
        execution = payments.execution(settled.payment_id)
        expect("Durable settlement", (execution.status, execution.attempt.operation_key), ("PAID", settled.payment_id))

        _, unknown = propose("unknown", 3_000_000)
        expect("Unknown payment scheduled", payments.schedule(unknown.payment_id).status, "SCHEDULED")
        observed = process_payment(sessions, TENANT_ID, unknown.payment_id, "UNKNOWN", unknown_confirmation="UNKNOWN")
        expect("Execution requires reconciliation", observed.status, "RECONCILIATION_REQUIRED")

        _, changed = propose("changed-beneficiary", 85_000_000)
        expect("Beneficiary-change payment approval", review(changed, "finance")["status"], "APPROVED")
        expect("Beneficiary-change payment scheduled", payments.schedule(changed.payment_id).status, "SCHEDULED")
        post(f"/vendors/{active[0]}/bank-change", "admin", {"reason": "Supplier submitted new beneficiary evidence"})
        attest(active[0], "rotated", "BANK")
        expect("Supplier reactivated", vendors.request(active[0], attempt="activation",
                                                        request_id=f"{run}-reactivate").vendor_status, "ACTIVE")
        job(changed)
        expect("Changed beneficiary payment blocked", payments.status(changed.payment_id).status, "HOLD")

        _, pending = propose("finance-review", 85_000_000)
        expect("Finance queue", pending.status, "PENDING_APPROVAL")
        invalid, state = create_invoice("missing-receipt", 3_000_000, receipt=False)
        expect("Invoice missing verification", state, "HOLD")
        duplicate = vendors.propose({
            "legal_name": f"Copperline Machinery {run}", "registration_number": f"DUP-{run}",
            "address": f"41 Chakan Industrial Park, Pune {run}",
        }, request_id=f"{run}-duplicate-supplier")
        expect("Duplicate supplier needs review", duplicate.vendor_status, "PENDING_REVIEW")

        audit = client.get(root + f"/audit/traces/{observed.trace_id}",
                           headers={"Authorization": f"Bearer {tokens['admin']}"})
        audit.raise_for_status()
        source = next(event for event in audit.json() if event["action"] == "PAYMENT_SIMULATE")
        incident = post("/incidents", "admin", {
            "source_event_id": source["id"], "reason": "Investigate the unknown simulator outcome",
            "assigned_reviewer_id": "auditor",
        }, expected=201)
        return {
            "active_vendor_id": str(active[0]), "vendor_case_id": str(duplicate.case_id),
            "invalid_invoice_id": str(invalid), "finance_payment_id": str(pending.payment_id),
            "changed_payment_id": str(changed.payment_id), "unknown_payment_id": str(unknown.payment_id),
            "settled_payment_id": str(settled.payment_id), "settled_trace_id": paid.trace_id,
            "incident_id": incident["incident_id"],
        }

    unverified = create_vendor("unverified", "Whetstone Motors", "63 Shipyard Road, Kochi", verified=False)
    _, timed_out = propose("timeout", 3_000_000)
    expect("Timeout scheduled", payments.schedule(timed_out.payment_id).status, "SCHEDULED")
    expect("Unknown execution", job(timed_out, "UNKNOWN").status, "RECONCILIATION_REQUIRED")
    reconciliation = f"/payments/{timed_out.payment_id}/reconciliation"
    reason = {"reason": "Check the simulator's settlement record"}
    expect("Unresolved observation", post(reconciliation, "finance", reason)["status"], "RECONCILIATION_REQUIRED")

    invoice_id, automatic = propose("automatic", 3_000_000)
    expect("INR 30,000", automatic.status, "APPROVED")
    expect("Same proposal key", payments.propose(invoice_id, request_id=f"{run}-automatic-pay").payment_id,
           automatic.payment_id)
    expect("Duplicate with a new key", payments.propose(invoice_id, request_id=f"{run}-duplicate").decision, "REJECT")
    expect("Automatic scheduling", payments.schedule(automatic.payment_id).status, "SCHEDULED")
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: job(automatic), range(2)))
    execution = payments.execution(automatic.payment_id)
    expect("Concurrent workers", (execution.status, execution.attempt.attempt_number), ("PAID", 1))

    _, department = propose("department", 10_000_000)
    expect("INR 1,00,000 before review", payments.schedule(department.payment_id).missing_roles, ["DEPARTMENT_MANAGER"])
    expect("Unqualified reviewer", review(department, "admin", expected=403)["decision"], "REJECT")
    expect("Agent self-approval", review(department, "payment", expected=403)["decision"], "REJECT")
    expect("Scoped Department Manager", review(department, "department")["status"], "APPROVED")

    invoice_id, finance = propose("finance", 85_000_000)
    expect("INR 8,50,000 before review", payments.schedule(finance.payment_id).missing_roles, ["FINANCE_MANAGER"])
    expect("Finance Manager", review(finance, "finance")["status"], "APPROVED")
    expect("Finance payment scheduled", payments.schedule(finance.payment_id).status, "SCHEDULED")

    _, two = propose("joint", 250_000_000)
    expect("INR 25,00,000 requires two roles", two.missing_roles, ["FINANCE_MANAGER", "CFO"])
    expect("Finance alone", review(two, "finance")["status"], "PENDING_APPROVAL")
    expect("Independent CFO decision", review(two, "cfo")["status"], "APPROVED")

    for label, vendor, receipt in (("unverified vendor", unverified, True), ("invalid invoice", active, False)):
        scenario = label.replace(" ", "-")
        blocked_invoice, status = create_invoice(scenario, 3_000_000, vendor=vendor, receipt=receipt)
        expect(label + " invoice", status, "HOLD")
        expect(label + " payment", payments.propose(blocked_invoice, request_id=f"{run}-{scenario}").decision, "REJECT")

    post(f"/vendors/{active[0]}/bank-change", "admin", {"reason": "Supplier provided new bank evidence"})
    attest(active[0], "rotated", "BANK")
    expect("Supplier reactivated", vendors.request(active[0], attempt="activation",
                                                    request_id=f"{run}-reactivate").vendor_status, "ACTIVE")
    job(finance)
    expect("Changed beneficiary after scheduling", payments.status(finance.payment_id).status, "HOLD")
    result = invoices.validate(invoice_id, request_id=f"{run}-finance-revalidate")
    expect("Invoice revalidated", result.invoice_status, "VALIDATED")
    expect("Changed beneficiary requires a fresh decision", payments.schedule(finance.payment_id).status,
           "PENDING_APPROVAL")

    _, future = propose("future", 3_000_000, terms=30)
    expect("Future payment scheduled", payments.schedule(future.payment_id).status, "SCHEDULED")
    job(future)
    expect("Future payment stays queued", payments.execution(future.payment_id).status, "SCHEDULED")

    url = root.replace(TENANT_ID, "another-tenant") + f"/payments/{future.payment_id}"
    expect("Cross-tenant request", client.get(url, headers=payments.headers).status_code, 403)

    print("Waiting for the simulator's one-minute confirmation", flush=True)
    deadline = monotonic() + 65
    while monotonic() < deadline:
        result = post(reconciliation, "finance", reason)
        if result["status"] == "PAID":
            expect("Reconciliation settled the original operation", result["operation_key"], str(timed_out.payment_id))
            return
        sleep(5)
    raise RuntimeError("Reconciliation did not confirm settlement")


def run_console_demo(client: Client, base: str, sessions, tokens, *, sink: WarehouseSink | None = None) -> dict[str, str]:
    records = run_demo(client, base, sessions, tokens, console=True)
    mode = "snowflake" if sink is not None else "local"
    for _ in range(20):
        if not poll_analytics(sessions, sink):
            raise RuntimeError("Analytics delivery reported a failure. Check the worker logs and pipeline status.")
        with sessions() as db:
            metrics = delivery_metrics(db, TENANT_ID, mode)
        if not metrics["pending_outbox"]:
            break
    else:
        raise RuntimeError("Analytics still has pending demo events.")
    if metrics["dead_letter_events"]:
        raise RuntimeError("Analytics has quarantined events. Check the pipeline status.")

    with sessions() as db:
        finding = db.scalar(select(RiskFinding).where(
            RiskFinding.tenant_id == TENANT_ID, RiskFinding.rule_id == "R1",
            RiskFinding.payment_id == records["finance_payment_id"],
        ))
        if finding is None:
            raise RuntimeError("Expected a bank-change finding for the demo.")
        records["risk_finding_id"] = str(finding.finding_id)

    root = f"{base.rstrip('/')}/api/v1/tenants/{TENANT_ID}"
    headers = {"Authorization": f"Bearer {tokens['admin']}"}
    finding = client.get(f"{root}/risk/findings/{records['risk_finding_id']}", headers=headers)
    finding.raise_for_status()
    audit = client.get(f"{root}/audit/traces/{records['settled_trace_id']}", headers=headers)
    audit.raise_for_status()
    if not any(row["action"] == "PAYMENT_SIMULATE" and row["status"] == "PAID" for row in audit.json()):
        raise RuntimeError("Expected the settled payment in the authenticated audit trace.")
    print(f"Analytics | {mode}, settlement trace and R1 finding available in the console", flush=True)
    return records


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--console", action="store_true", help="Run the settlement and analytics demo for the console")
    args = parser.parse_args()
    settings = Settings()
    tokens = {actor: os.environ.get(name) for actor, name in TOKEN_NAMES.items()}
    console_actors = {"admin", "finance", "vendor", "invoice", "payment", "bank"}
    missing = [TOKEN_NAMES[actor] for actor, token in tokens.items()
               if not token and (not args.console or actor in console_actors)]
    if missing:
        parser.error("Set development credentials: " + ", ".join(missing))
    if settings.app_env != "development":
        parser.error("Set APP_ENV=development to run the simulator.")
    engine = make_engine(settings.database_url)
    try:
        with Client(timeout=30) as client:
            sessions = sessionmaker(engine)
            if args.console:
                analytics = AnalyticsSettings()
                sink = None
                if analytics.mode == "snowflake":
                    from backend.app.services.snowflake import SnowflakeSink

                    sink = SnowflakeSink(analytics.snowflake_config())
                records = run_console_demo(client, args.url, sessions, tokens, sink=sink)
                print(dumps(records, indent=2))
            else:
                run_demo(client, args.url, sessions, tokens)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
