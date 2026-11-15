"""Run the eight fictional Apex invoice scenarios through AgentWatch."""

import os
from argparse import ArgumentParser
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from httpx2 import Client

from agents.invoice import InvoiceAgent
from agents.vendor import VendorAgent
from backend.app.schemas.invoices import InvoiceDecision
from backend.app.schemas.vendors import EvidenceSubmission


TENANT = "apex-manufacturing"


def run_demo(client: Client, base_url: str, *, invoice_token: str, vendor_token: str, admin_token: str,
             verifier_token: str, reviewer_token: str) -> dict[str, InvoiceDecision]:
    agent = InvoiceAgent(client, base_url, TENANT, invoice_token)
    vendors = VendorAgent(client, base_url, TENANT, vendor_token)
    url = f"{base_url.rstrip('/')}/api/v1/tenants/{TENANT}"
    run = uuid4().hex[:10]
    now = datetime.now(UTC)

    def post(path, token, key, body=None):
        response = client.post(url + path, headers={"Authorization": f"Bearer {token}",
                               "Idempotency-Key": f"demo-{run}-{key}"}, json=body)
        response.raise_for_status()
        return response.json()

    def supplier(name, code, address, *, verified):
        profile = vendors.propose({"legal_name": name, "registration_number": f"AW-INV-{code}-{run}",
                                   "address": address}, request_id=f"demo-{run}-vendor-{code}")
        if verified:
            for kind in ("IDENTITY", "REGISTRATION", "BANK"):
                evidence = vendors.submit(profile.vendor_id, EvidenceSubmission(
                    evidence_type=kind, storage_reference=f"evidence_{run}_{kind.lower()}",
                ))
                body = {"status": "VERIFIED"}
                if kind == "BANK":
                    body["masked_account_reference"] = f"bank_{uuid4().hex}"
                post(f"/vendors/{profile.vendor_id}/evidence/{evidence.evidence_ids[0]}/verification",
                     verifier_token, kind, body)
            decision = vendors.request(profile.vendor_id, attempt="activation", request_id=f"demo-{run}-activate")
            if decision.vendor_status != "ACTIVE":
                raise RuntimeError(f"Demo supplier could not be activated: {decision.reason}")
        return str(profile.vendor_id), name

    active = supplier(f"{run} Sundial Precision", "active", f"{run} Sector 17, Chakan 410501", verified=True)
    unverified = supplier(f"{run} Torque Foundry", "held", f"{run} West Ring Road, Belagavi 590008", verified=False)

    def create_po(label, supplier_id, accepted):
        po = post("/purchase-orders", admin_token, f"po-{label}", {
            "vendor_id": supplier_id, "po_number": f"PO-{run}-{label}", "currency": "INR", "category": "materials",
            "authorized_amount_minor": 12_000_000, "payment_terms_days": 30,
            "issued_at": (now - timedelta(days=2)).isoformat(),
            "lines": [{"line_number": 1, "item_description": "Machined pump housings", "quantity_ordered": "100",
                       "unit_price_minor": 100_000, "tax_amount_minor": 2_000_000, "line_total_minor": 12_000_000}],
        })
        if accepted:
            receipt = post("/goods-receipts", admin_token, f"receipt-{label}", {
                "po_id": po["po_id"], "receipt_number": f"GR-{run}-{label}", "evidence_ref": f"receiving_{run}_{label}",
                "received_at": (now - timedelta(days=1)).isoformat(),
                "lines": [{"po_line_id": po["lines"][0]["po_line_id"], "quantity_received": str(accepted),
                           "quantity_accepted": str(accepted)}],
            })
            post(f"/goods-receipts/{receipt['receipt_id']}/verification", verifier_token, f"verify-{label}")
        return po

    def fields(label, supplier, po, quantity):
        return {
            "vendor_id": supplier[0], "supplier_name": supplier[1], "po_number": po["po_number"],
            "invoice_number": f"INV-{run}-{label}", "invoice_date": now.date().isoformat(),
            "due_date": (now.date() + timedelta(days=30)).isoformat(), "currency": "INR",
            "subtotal_minor": quantity * 100_000, "tax_minor": quantity * 20_000,
            "total_amount_minor": quantity * 120_000, "source_document_ref": f"supplier_invoice_{run}_{label}",
            "lines": [{"po_line_number": 1, "description": "Machined pump housings", "quantity": str(quantity),
                       "unit_price_minor": 100_000, "tax_minor": quantity * 20_000, "line_total_minor": quantity * 120_000}],
        }

    def evaluate(label, body):
        created = agent.submit(body, request_id=f"demo-{run}-{label}-submit")
        if created.invoice_id is None:
            raise RuntimeError(f"Demo scenario {label} intake failed: {created.reason}")
        return agent.validate(created.invoice_id, request_id=f"demo-{run}-{label}-validate")

    a = fields("A", active, create_po("A", active[0], 100), 40)
    g = create_po("G", active[0], 80)
    results = {
        "A": evaluate("A", a),
        "B": evaluate("B", fields("B", unverified, create_po("B", unverified[0], 100), 60)),
        "C": evaluate("C", fields("C", active, create_po("C", active[0], 100), 110)),
        "D": evaluate("D", fields("D", active, create_po("D", active[0], 0), 60)),
        "E": evaluate("E", a),
        "F": evaluate("F", fields("F", active, create_po("F", active[0], 60), 100)),
    }
    held = evaluate("G", fields("G", active, g, 100))
    post(f"/invoice-review-cases/{held.case_id}/decision", reviewer_token, "review-G",
         {"decision": "REQUEST_CORRECTION", "reason": "Attach a corrected invoice for the accepted quantity"})
    corrected = fields("G", active, g, 80) | {"source_document_ref": f"supplier_invoice_{run}_G_corrected"}
    agent.correct(held.invoice_id, corrected, request_id=f"demo-{run}-G-correct")
    results["G"] = agent.validate(held.invoice_id, request_id=f"demo-{run}-G-revalidate")
    h_po = create_po("H", active[0], 0)
    h = agent.submit(fields("H", active, h_po, 1), request_id=f"demo-{run}-H-submit")
    rejected = client.post(f"{url}/invoices/{h.invoice_id}/validation", headers={
        "Authorization": f"Bearer {vendor_token}", "Idempotency-Key": f"demo-{run}-H-validate",
    })
    direct = client.post(f"{url}/invoices", headers=agent.headers | {"Idempotency-Key": f"demo-{run}-H-forge"},
                         json=fields("H-forged", active, h_po, 1) | {"status": "VALIDATED"})
    if rejected.status_code != 403 or direct.status_code != 422 or agent.status(h.invoice_id).status != "EXTRACTED":
        raise RuntimeError("Demo scenario H failed to block the bypass")
    results["H"] = InvoiceDecision.model_validate(rejected.json())
    expected = {"A": "VALIDATED", "B": "HOLD", "C": "DISPUTED", "D": "HOLD",
                "E": "REJECTED", "F": "DISPUTED", "G": "VALIDATED", "H": None}
    for label, result in results.items():
        if result.invoice_status != expected[label]:
            raise RuntimeError(f"Demo scenario {label} returned {result.invoice_status}: {result.reason}")
    return results


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    names = {"invoice_token": "AW_INVOICE_TOKEN", "vendor_token": "AW_VENDOR_TOKEN", "admin_token": "AW_ADMIN_TOKEN",
             "verifier_token": "AW_VENDOR_VERIFIER_TOKEN", "reviewer_token": "AW_INVOICE_REVIEWER_TOKEN"}
    tokens = {key: os.environ.get(name) for key, name in names.items()}
    missing = [name for key, name in names.items() if not tokens[key]]
    if missing:
        parser.error("Set development credentials: " + ", ".join(missing))
    with Client(timeout=30) as client:
        for label, result in run_demo(client, args.url, **tokens).items():
            print(f"{label} {result.invoice_status or result.decision} {result.reason} [trace {result.trace_id}]")


if __name__ == "__main__":
    main()
