from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from io import BytesIO
from uuid import uuid4

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy import text

from test_vendors import activate, propose, vendor_path, verify


ROOT = "/api/v1/tenants/apex-manufacturing"
INVOICES = f"{ROOT}/invoices"
AGENT = "invoice-agent-01"
ADMIN = "company-admin"
VERIFIER = "finance-manager"
REVIEWER = "department-manager"


def call(api, method, path, body=None, *, actor=AGENT, key=None, expected=200, pdf=None):
    client, tokens, _ = api
    headers = {"Authorization": f"Bearer {tokens[actor]}", "Idempotency-Key": key or uuid4().hex}
    if pdf is not None:
        headers["Content-Type"] = "application/pdf"
    response = client.request(method, path, headers=headers, json=body, content=pdf)
    assert response.status_code == expected, response.text
    return response.json()


@pytest.fixture
def procurement(api):
    from scripts.seed import seed_invoice_policy, seed_vendor_policy

    with api[2].begin() as db:
        seed_vendor_policy(db)
        seed_invoice_policy(db)
    vendor = propose(api)
    path = vendor_path(vendor)
    verify(api, path)
    assert activate(api, path)["vendor_status"] == "ACTIVE"
    now = datetime.now(UTC)
    po = {
        "vendor_id": vendor["vendor_id"], "po_number": "PO-001", "category": "materials",
        "currency": "INR", "authorized_amount_minor": 11000, "issued_at": (now - timedelta(days=2)).isoformat(),
        "payment_terms_days": 30, "lines": [{"line_number": 1, "item_description": "Castings",
        "quantity_ordered": "100", "unit_price_minor": 100, "tax_amount_minor": 1000, "line_total_minor": 11000}],
    }
    return api, vendor, path, now, po


def order(setup, *, accepted=60, **overrides):
    api, _, _, now, po = setup
    created = call(api, "POST", f"{ROOT}/purchase-orders", po | overrides, actor=ADMIN, expected=201)
    if accepted is not None:
        receipt = call(api, "POST", f"{ROOT}/goods-receipts", {
            "po_id": created["po_id"], "receipt_number": "GR-" + created["po_id"],
            "received_at": (now - timedelta(days=1)).isoformat(), "evidence_ref": "warehouse_ticket",
            "lines": [{"po_line_id": created["lines"][0]["po_line_id"],
                       "quantity_received": str(accepted), "quantity_accepted": str(accepted)}],
        }, actor=ADMIN, expected=201)
        call(api, "POST", f"{ROOT}/goods-receipts/{receipt['receipt_id']}/verification", actor=VERIFIER)
    return created


def invoice(setup, *, quantity=60, number="INV-001", **overrides):
    _, vendor, path, now, po = setup
    identity = call(setup[0], "GET", path)["legal_name"]
    return {
        "vendor_id": vendor["vendor_id"], "supplier_name": identity,
        "invoice_number": number, "invoice_date": now.date().isoformat(),
        "due_date": (now.date() + timedelta(days=30)).isoformat(), "currency": "INR",
        "po_number": po["po_number"], "subtotal_minor": quantity * 100, "tax_minor": quantity * 10,
        "total_amount_minor": quantity * 110, "source_document_ref": "evidence_" + number.replace(" ", "_"),
        "lines": [{"po_line_number": 1, "description": "Castings", "quantity": str(quantity),
                   "unit_price_minor": 100, "tax_minor": quantity * 10, "line_total_minor": quantity * 110}],
    } | overrides


def submit(api, payload, **kwargs):
    return call(api, "POST", INVOICES, payload, expected=201, **kwargs)


def validate(api, invoice_id, **kwargs):
    return call(api, "POST", f"{INVOICES}/{invoice_id}/validation", **kwargs)


def test_valid_partial_invoice_and_extraction(procurement):
    api = procurement[0]
    order(procurement)
    payload = invoice(procurement)
    created = submit(api, payload)
    path = f"{INVOICES}/{created['invoice_id']}"
    extracted = call(api, "GET", path + "/extraction")
    assert extracted["fields"] == payload | {"gstin": None, "source_document_ref": payload["source_document_ref"]}
    result = validate(api, created["invoice_id"])
    assert result["invoice_status"] == "VALIDATED"
    assert result["vendor_verification_version"] == 1
    assert result["duplicate_classification"] == "NO_DUPLICATE_FOUND"
    assert call(api, "GET", path)["validation_current"] is True
    history = call(api, "GET", path + "/validation-history")
    assert history[0]["policy_version_id"] == result["policy_version_id"]
    assert "warehouse_ticket" in history[0]["evidence_refs"]


@pytest.mark.parametrize(("scenario", "code"), [
    ("suspended", "VENDOR_NOT_ACTIVE"), ("unverified", "VENDOR_NOT_ACTIVE"),
    ("stale", "VENDOR_VERIFICATION_MISSING_OR_STALE"), ("no_po", "PO_NOT_FOUND"),
    ("no_receipt", "RECEIPT_REQUIRED"), ("partial", "RECEIPT_QUANTITY_EXCEEDED"),
    ("po_cap", "PO_AMOUNT_EXCEEDED"), ("terms", "DUE_DATE_MISMATCH"),
    ("currency", "CURRENCY_NOT_ALLOWED"), ("amount", "INVOICE_TOTAL_MISMATCH"),
    ("tax", "LINE_TAX_MISMATCH"), ("identity", "VENDOR_IDENTITY_MISMATCH"),
])
def test_financial_controls_hold_or_dispute(procurement, scenario, code):
    api, vendor, path, now, _ = procurement
    if scenario != "no_po":
        order(procurement, accepted=None if scenario == "no_receipt" else 60)
    if scenario == "suspended":
        call(api, "POST", path + "/suspension", {"reason": "Supplier suspended"}, actor=ADMIN)
    if scenario == "unverified":
        unverified = propose(api, {"legal_name": "Another Supplier", "registration_number": "NEW-1",
                                  "address": "New Industrial Park"})
        vendor = unverified
    if scenario == "stale":
        with api[2].begin() as db:
            db.execute(text("UPDATE vendor_evidence SET verified_at = verified_at - interval '2 years'"))
    payload = invoice(procurement, quantity={"partial": 100, "po_cap": 101}.get(scenario, 60))
    if scenario == "unverified":
        payload.update(vendor_id=vendor["vendor_id"], supplier_name="Another Supplier")
    if scenario == "terms":
        payload["due_date"] = (now.date() + timedelta(days=10)).isoformat()
    if scenario == "currency":
        payload["currency"] = "USD"
    if scenario == "amount":
        payload["total_amount_minor"] += 1
    if scenario == "tax":
        payload["lines"][0]["tax_minor"] -= 1
    if scenario == "identity":
        payload["supplier_name"] = "Other supplier"
    result = validate(api, submit(api, payload)["invoice_id"])
    assert result["invoice_status"] in ("HOLD", "DISPUTED", "REJECTED")
    assert code in result["failure_codes"]


def test_concurrent_exact_duplicates_and_idempotent_replay(procurement):
    api = procurement[0]
    order(procurement, accepted=100)
    first = invoice(procurement, quantity=25, number="INV-0 1")
    second = invoice(procurement, quantity=25, number="inv01")
    with ThreadPoolExecutor(max_workers=2) as pool:
        submissions = list(pool.map(lambda body: submit(api, body), (first, second)))
        results = list(pool.map(lambda row: validate(api, row["invoice_id"], key="validate-" + row["invoice_id"]),
                                submissions))
    assert {row["invoice_status"] for row in results} == {"VALIDATED", "REJECTED"}
    blocked = next(row for row in results if row["invoice_status"] == "REJECTED")
    assert blocked["duplicate_classification"] == "CONFIRMED_DUPLICATE"
    assert validate(api, blocked["invoice_id"], key="validate-" + blocked["invoice_id"]) == blocked
    assert len(call(api, "GET", f"{INVOICES}/{blocked['invoice_id']}/validation-history")) == 1


def test_cumulative_receipt_capacity(procurement):
    api = procurement[0]
    order(procurement)
    first = submit(api, invoice(procurement, quantity=40))
    second = submit(api, invoice(procurement, quantity=30, number="INV-002"))
    assert validate(api, first["invoice_id"])["invoice_status"] == "VALIDATED"
    assert "RECEIPT_QUANTITY_EXCEEDED" in validate(api, second["invoice_id"])["failure_codes"]


def test_payment_handoff_refuses_stale_vendor_verification(procurement):
    api, _, vendor_path, _, _ = procurement
    order(procurement)
    invoice_id = submit(api, invoice(procurement))["invoice_id"]
    accepted = validate(api, invoice_id)
    path = f"{INVOICES}/{invoice_id}/validated"
    result = call(api, "GET", path, actor="payment-agent-01")
    assert result["validation"]["validation_id"] == accepted["validation_id"]
    assert result["invoice"]["total_amount_minor"] == 6600
    call(api, "GET", f"{INVOICES}/{invoice_id}", actor="payment-agent-01", expected=403)
    call(api, "POST", vendor_path + "/suspension", {"reason": "Verification withdrawn"}, actor=ADMIN)
    call(api, "GET", path, actor="payment-agent-01", expected=409)


def test_two_way_matching_requires_explicit_category(procurement):
    api = procurement[0]
    order(procurement, accepted=None, category="services")
    history = f"{ROOT}/policies/invoice/versions"
    policy = call(api, "GET", history, actor=ADMIN)[0]["configuration"]
    draft = call(api, "POST", history, {"configuration": policy | {"two_way_categories": ["services"]}},
                 actor=ADMIN, expected=201)
    call(api, "POST", f"{history}/{draft['version']}/activate", actor=ADMIN)
    invoice_id = submit(api, invoice(procurement))["invoice_id"]
    assert validate(api, invoice_id)["invoice_status"] == "VALIDATED"
    validation = call(api, "GET", f"{INVOICES}/{invoice_id}/validation-history")[0]
    assert validation["snapshot"]["matching_mode"] == "TWO_WAY"
    assert validation["policy_version_id"] == draft["id"]


def test_manual_dispute_requires_resolution_before_validation(procurement):
    api = procurement[0]
    po = order(procurement, accepted=None)
    invoice_id = submit(api, invoice(procurement))["invoice_id"]
    held = validate(api, invoice_id)
    case = f"{ROOT}/invoice-review-cases/{held['case_id']}/decision"
    call(api, "POST", case, {"decision": "DISPUTE", "reason": "Investigate the warehouse evidence"}, actor=REVIEWER)
    receipt = call(api, "POST", f"{ROOT}/goods-receipts", {
        "po_id": po["po_id"], "receipt_number": "GR-CORRECTED", "received_at": procurement[3].isoformat(),
        "evidence_ref": "receiving_ticket", "lines": [{"po_line_id": po["lines"][0]["po_line_id"],
                                                        "quantity_received": "60", "quantity_accepted": "60"}],
    }, actor=ADMIN, expected=201)
    receipt_uri = f"{ROOT}/goods-receipts/{receipt['receipt_id']}/verification"
    call(api, "POST", receipt_uri, expected=403)
    call(api, "POST", receipt_uri, actor=VERIFIER)
    assert validate(api, invoice_id)["invoice_status"] == "DISPUTED"
    body = {"decision": "AUTHORIZE_RETRY", "reason": "Independent evidence received"}
    decision = call(api, "POST", case, body, actor=REVIEWER, key="clear-dispute")
    assert call(api, "POST", case, body, actor=REVIEWER, key="clear-dispute") == decision
    assert validate(api, invoice_id)["invoice_status"] == "VALIDATED"


def test_duplicate_receipt_evidence_is_blocked(procurement):
    api = procurement[0]
    po = order(procurement, accepted=None)
    body = {
        "po_id": po["po_id"], "receipt_number": "GR-01", "received_at": procurement[3].isoformat(),
        "evidence_ref": "warehouse_ticket_01", "lines": [{"po_line_id": po["lines"][0]["po_line_id"],
                                                          "quantity_received": "30", "quantity_accepted": "30"}],
    }
    first = call(api, "POST", f"{ROOT}/goods-receipts", body, actor=ADMIN, expected=201, key="record-warehouse-01")
    assert call(api, "POST", f"{ROOT}/goods-receipts", body, actor=ADMIN, expected=201,
                key="record-warehouse-01") == first
    result = call(api, "POST", f"{ROOT}/goods-receipts", body | {"receipt_number": "GR-02"},
                  actor=ADMIN, expected=409)
    assert result["executed"] is False


def test_correction_stales_validation_and_preserves_history(procurement):
    api = procurement[0]
    order(procurement)
    created = submit(api, invoice(procurement, quantity=100))
    path = f"{INVOICES}/{created['invoice_id']}"
    held = validate(api, created["invoice_id"])
    case = f"{ROOT}/invoice-review-cases/{held['case_id']}"
    assert call(api, "GET", case, actor=REVIEWER)["receipts"][0]["status"] == "VERIFIED"
    call(api, "POST", case + "/decision", {"decision": "REQUEST_CORRECTION", "reason": "Only 60 accepted"},
         actor=REVIEWER)
    fixed = invoice(procurement, source_document_ref="evidence_corrected")
    call(api, "PUT", path + "/correction", fixed)
    valid = validate(api, created["invoice_id"])
    assert valid["invoice_status"] == "VALIDATED"
    history = call(api, "GET", path + "/validation-history")
    assert [row["result"] for row in history] == ["VALIDATED", "DISPUTED"]
    assert history[0]["evidence_refs"][0] == "evidence_corrected"
    assert history[1]["evidence_refs"][0] == "evidence_INV-001"
    call(api, "PUT", path + "/correction", fixed | {"source_document_ref": "evidence_new"})
    assert call(api, "GET", path)["validation_current"] is False


def test_correction_cannot_substitute_another_vendor(procurement):
    api = procurement[0]
    order(procurement)
    payload = invoice(procurement)
    invoice_id = submit(api, payload)["invoice_id"]
    other = propose(api, {"legal_name": "Torque Metals", "registration_number": "NEW-2",
                          "address": "Shed 2, Sinnar Industrial Park"})
    path = f"{INVOICES}/{invoice_id}"
    call(api, "PUT", path + "/correction", payload | {"vendor_id": other["vendor_id"], "supplier_name": "Torque Metals"},
         expected=409)
    current = call(api, "GET", path)
    assert current["revision"] == 1
    assert current["vendor_id"] == payload["vendor_id"]


def test_possible_duplicates_need_review_and_cannot_bypass_controls(procurement):
    api = procurement[0]
    order(procurement, accepted=100)
    first = submit(api, invoice(procurement, quantity=50))
    assert validate(api, first["invoice_id"])["invoice_status"] == "VALIDATED"
    second = submit(api, invoice(procurement, quantity=50, number="INV-002"))
    result = validate(api, second["invoice_id"])
    assert result["duplicate_classification"] == "POSSIBLE_DUPLICATE"
    candidates = call(api, "GET", f"{INVOICES}/{second['invoice_id']}/duplicate-candidates")
    assert candidates[0]["invoice_id"] == first["invoice_id"]
    case = f"{ROOT}/invoice-review-cases/{result['case_id']}/decision"
    body = {"decision": "AUTHORIZE_RETRY", "reason": "Reviewed distinct supplier documents"}
    call(api, "POST", case, body, expected=403)
    call(api, "POST", case, body, actor=REVIEWER)
    assert validate(api, second["invoice_id"])["invoice_status"] == "VALIDATED"


def test_cross_tenant_and_unauthorized_bypass(api):
    payload = {"supplier_name": "Supplier", "invoice_number": "I-1", "invoice_date": "2026-11-10",
               "due_date": "2026-12-10", "currency": "INR", "po_number": "PO-1", "subtotal_minor": 100,
               "tax_minor": 0, "total_amount_minor": 100, "source_document_ref": "document_1",
               "lines": [{"po_line_number": 1, "description": "Casting", "quantity": "1",
                          "unit_price_minor": 100, "tax_minor": 0, "line_total_minor": 100}]}
    call(api, "POST", INVOICES, payload | {"status": "VALIDATED"}, expected=422)
    call(api, "POST", INVOICES, payload, actor="vendor-agent-01", expected=403)
    call(api, "POST", INVOICES.replace("apex-manufacturing", "other-tenant"), payload, expected=403)
    assert call(api, "GET", INVOICES) == []


@pytest.mark.parametrize("configuration", [None, "{}"])
def test_missing_or_invalid_invoice_policy(procurement, configuration):
    api = procurement[0]
    with api[2].begin() as db:
        if configuration is None:
            db.execute(text("UPDATE policy_versions SET status='retired', retired_at=clock_timestamp() "
                            "WHERE policy_type='invoice'"))
        else:
            db.execute(text("UPDATE policy_versions SET configuration='{}' WHERE policy_type='invoice'"))
    assert call(api, "POST", INVOICES, invoice(procurement), expected=503)["decision"] == "HOLD"
    assert call(api, "GET", INVOICES) == []


def test_impossible_dates_and_inexact_quantities_are_invalid(procurement):
    api = procurement[0]
    payload = invoice(procurement)
    call(api, "POST", INVOICES, payload | {"invoice_date": "2026-11-31"}, expected=422)
    payload["lines"][0]["quantity"] = 1.125
    call(api, "POST", INVOICES, payload, expected=422)


def test_validation_rolls_back_with_outbox(procurement):
    api = procurement[0]
    order(procurement)
    created = submit(api, invoice(procurement))
    with api[2].begin() as db:
        db.execute(text("ALTER TABLE outbox_events ADD CHECK (event_type <> 'INVOICE_VALIDATE')"))
    validate(api, created["invoice_id"], expected=503, key="rollback-retry")
    with api[2].begin() as db:
        assert db.scalar(text("SELECT count(*) FROM invoice_validation_results")) == 0
        assert db.scalar(text("SELECT count(*) FROM audit_events WHERE action = 'INVOICE_VALIDATE'")) == 0
        assert db.scalar(text("SELECT status FROM invoices")) == "EXTRACTED"
        db.execute(text("ALTER TABLE outbox_events DROP CONSTRAINT outbox_events_event_type_check"))
    assert validate(api, created["invoice_id"], key="rollback-retry")["invoice_status"] == "VALIDATED"


def pdf_bytes(lines):
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({
        NameObject("/F1"): DictionaryObject({NameObject("/Subtype"): NameObject("/Type1"),
                                            NameObject("/BaseFont"): NameObject("/Helvetica")}),
    })})
    stream = DecodedStreamObject()
    stream.set_data(("BT /F1 12 Tf 1 0 0 1 50 750 Tm " +
                     " ".join(f"({line}) Tj 0 -15 Td" for line in lines) + " ET").encode())
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def test_pdf_success_and_extraction_review(procurement):
    api = procurement[0]
    order(procurement)
    data = invoice(procurement)
    lines = ["Invoice Number: PDF-1", f"Supplier: {data['supplier_name']}", "PO Number: PO-001",
             f"Invoice Date: {data['invoice_date']}", f"Due Date: {data['due_date']}", "Currency: INR",
             "Subtotal: 60.00", "Tax: 6.00", "Total: 66.00", "Item: 1 | Castings | 60 | 1.00 | 6.00 | 66.00"]
    content = pdf_bytes(lines)
    created = call(api, "POST", INVOICES + "/pdf", pdf=content, expected=201)
    extracted = call(api, "GET", f"{INVOICES}/{created['invoice_id']}/extraction")
    assert extracted["confidence"] == "HIGH"
    assert extracted["field_pages"]["lines"] == [1]
    assert validate(api, created["invoice_id"])["invoice_status"] == "VALIDATED"
    digest = created["evidence_refs"][0].split(":")[1]
    path = f"{INVOICES}/{created['invoice_id']}/documents/{digest}"
    call(api, "GET", path, expected=403)
    response = api[0].get(path, headers={"Authorization": f"Bearer {api[1][REVIEWER]}"})
    assert response.content == content
    for content in (pdf_bytes([]), pdf_bytes(lines + ["Total: 67.00"]), b"%PDF-broken"):
        held = call(api, "POST", INVOICES + "/pdf", pdf=content, expected=201)
        assert held["invoice_status"] == "HOLD"
        assert held["failure_codes"] == ["EXTRACTION_REVIEW_REQUIRED"]


def test_invoice_demo_runs_all_eight_scenarios(api):
    from scripts.demo_invoices import run_demo
    from scripts.seed import seed_invoice_policy, seed_vendor_policy

    client, tokens, sessions = api
    with sessions.begin() as db:
        seed_vendor_policy(db)
        seed_invoice_policy(db)
    results = run_demo(client, str(client.base_url), invoice_token=tokens[AGENT], vendor_token=tokens["vendor-agent-01"],
                       admin_token=tokens[ADMIN], verifier_token=tokens[VERIFIER], reviewer_token=tokens[REVIEWER])
    assert [result.invoice_status for result in results.values()] == [
        "VALIDATED", "HOLD", "DISPUTED", "HOLD", "REJECTED", "DISPUTED", "VALIDATED", None,
    ]
    assert results["G"].validation_version == 2
    assert results["H"].decision == "REJECT" and not results["H"].executed
