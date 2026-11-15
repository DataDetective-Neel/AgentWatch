from hashlib import sha256
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from backend.app.core.security import Identity
from backend.app.models.invoices import (
    Invoice, InvoiceDocument, InvoiceLine, InvoiceReviewCase, InvoiceValidation, PurchaseOrder,
)
from backend.app.models.vendors import Vendor, VendorAlias
from backend.app.policies.invoices import check_vendor, duplicate_candidates, match_invoice, verified_receipts
from backend.app.schemas.invoices import (
    ExtractionResult, InvoiceDecision, InvoiceRead, PurchaseOrderRead, ReceiptRead, ReviewInput,
)
from backend.app.services.gateway import ExecutionContext, fingerprint
from backend.app.services.invoice_extraction import extract_pdf
from backend.app.services.policies import active_version, policy_configuration
from backend.app.services.vendor_duplicates import normalize_text
from backend.app.services.vendors import vendors_for


TRANSITIONS = {
    "RECEIVED": {"EXTRACTED", "HOLD"},
    "EXTRACTED": {"PENDING_VALIDATION", "RECEIVED"},
    "PENDING_VALIDATION": {"VALIDATED", "HOLD", "DISPUTED", "REJECTED"},
    "VALIDATED": {"RECEIVED", "PENDING_VALIDATION"},
    "HOLD": {"RECEIVED", "PENDING_VALIDATION", "DISPUTED", "REJECTED"},
    "DISPUTED": {"RECEIVED", "PENDING_VALIDATION", "HOLD", "REJECTED"},
    "REJECTED": set(),
}
DISPUTE_CODES = {
    "VENDOR_IDENTITY_MISMATCH", "PO_VENDOR_MISMATCH", "PO_CURRENCY_MISMATCH", "PO_AMOUNT_EXCEEDED",
    "PO_QUANTITY_EXCEEDED", "PO_LINE_AMOUNT_EXCEEDED", "RECEIPT_QUANTITY_EXCEEDED", "RECEIPT_AMOUNT_EXCEEDED",
    "RECEIPT_LINE_AMOUNT_EXCEEDED", "UNIT_PRICE_MISMATCH", "LINE_TAX_MISMATCH", "INVOICE_TAX_MISMATCH",
    "LINE_TOTAL_MISMATCH", "INVOICE_TOTAL_MISMATCH",
    "MANUAL_DISPUTE_UNRESOLVED",
}


def scoped(model, tenant: str):
    return select(model).where(model.tenant_id == tenant)


def require_record(db: Session, model, tenant: str, record_id: UUID, label: str):
    row = db.get(model, (tenant, record_id))
    if row is None:
        raise HTTPException(404, f"{label} not found")
    return row


def get_invoice(db: Session, caller: Identity, tenant: str, invoice_id: UUID) -> Invoice:
    invoice = require_record(db, Invoice, tenant, invoice_id, "Invoice")
    if caller.kind == "agent" and (caller.agent_kind != "invoice" or invoice.submitted_by != caller.id):
        raise HTTPException(403, "Invoice access denied")
    return invoice


def invoice_validations(invoice: Invoice):
    return scoped(InvoiceValidation, invoice.tenant_id).where(InvoiceValidation.invoice_id == invoice.invoice_id
        ).order_by(InvoiceValidation.validation_version.desc())


def invoice_read(db: Session, invoice: Invoice) -> InvoiceRead:
    result = InvoiceRead.model_validate(invoice)
    if invoice.status != "VALIDATED":
        return result
    version = active_version(db, invoice.tenant_id, "invoice")
    last = db.scalar(invoice_validations(invoice).limit(1))
    if (version is None or last is None or last.result != "VALIDATED" or last.revision != invoice.revision
            or last.policy_version_id != version.id or last.validation_version != invoice.validation_version):
        return result
    try:
        policy = policy_configuration(version)
    except HTTPException:
        return result
    now = db.scalar(select(func.clock_timestamp()))
    vendor = check_vendor(db, invoice, policy, now)
    po = db.get(PurchaseOrder, (invoice.tenant_id, invoice.po_id))
    if (vendor.failures or vendor.version != last.vendor_verification_version or po is None
            or po.status != "AUTHORIZED" or vendor.policy_version != last.snapshot["vendor_policy_version_id"]
            or [str(ref) for ref in vendor.evidence_ids] != last.snapshot["vendor_evidence_ids"]):
        return result
    previous_receipts = {receipt["receipt_id"]: receipt for receipt in last.snapshot["receipts"]}
    current_receipts = {str(receipt.receipt_id): ReceiptRead.model_validate(receipt).model_dump(mode="json")
                        for receipt in verified_receipts(db, invoice.tenant_id, po.po_id)}
    result.validation_current = (
        last.snapshot["policy_configuration"] == version.configuration
        and last.snapshot["purchase_order"] == PurchaseOrderRead.model_validate(po).model_dump(mode="json")
        and last.snapshot["invoice_extraction"] == invoice.extraction
        and all(current_receipts.get(receipt_id) == snapshot for receipt_id, snapshot in previous_receipts.items())
    )
    return result


class InvoiceWorkflow:
    def __init__(self, db: Session, caller: Identity, context: ExecutionContext, trace_id: str):
        self.db = db
        self.caller = caller
        self.tenant = caller.tenant_id
        self.context = context
        self.trace = trace_id
        self.invoice: Invoice | None = None
        self.transitions = []

    def transition(self, status):
        invoice = self.invoice
        if invoice.status != status:
            if status not in TRANSITIONS[invoice.status]:
                raise HTTPException(409, f"Invoice cannot transition from {invoice.status} to {status}")
            invoice.status = status
            invoice.updated_at = self.context.now
            self.transitions.append(status)

    def result(self, decision, reason: str, **details) -> InvoiceDecision:
        invoice = self.invoice
        evidence = [invoice.source_document_ref] if invoice.source_document_ref else []
        return InvoiceDecision(decision=decision, executed=True, reason=reason, trace_id=self.trace,
                               invoice_id=invoice.invoice_id, invoice_status=invoice.status,
                               transitions=self.transitions, validation_version=invoice.validation_version,
                               **({"evidence_refs": evidence, "po_id": invoice.po_id} | details))

    def resolve_vendor(self, fields) -> UUID | None:
        if fields.vendor_id is not None:
            return self.db.scalar(vendors_for(self.tenant).with_only_columns(Vendor.vendor_id)
                                  .where(Vendor.vendor_id == fields.vendor_id))
        if fields.gstin is not None:
            query = vendors_for(self.tenant).where(Vendor.gstin == fields.gstin)
        else:
            name = normalize_text(fields.supplier_name)
            aliases = scoped(VendorAlias, self.tenant).with_only_columns(VendorAlias.vendor_id).where(
                VendorAlias.normalized_name == name,
            )
            query = vendors_for(self.tenant).where(or_(Vendor.normalized_name == name, Vendor.vendor_id.in_(aliases)))
        ids = list(self.db.scalars(query.with_only_columns(Vendor.vendor_id).limit(2)))
        return ids[0] if len(ids) == 1 else None

    def associate(self, fields) -> PurchaseOrder | None:
        if self.invoice.vendor_id is None:
            self.invoice.vendor_id = self.resolve_vendor(fields)
        po = self.db.scalar(scoped(PurchaseOrder, self.tenant).where(PurchaseOrder.po_number == fields.po_number))
        self.invoice.po_id = po.po_id if po is not None else None
        return po

    def store(self, extraction: ExtractionResult, *, content: bytes | None = None,
              invoice_id: UUID | None = None) -> InvoiceDecision:
        db, now = self.db, self.context.now
        fields = extraction.fields
        if invoice_id is None:
            self.invoice = Invoice(tenant_id=self.tenant, submitted_by=self.caller.id, status="RECEIVED",
                                   created_at=now, updated_at=now, validation_version=0, revision=1)
            self.transitions.append("RECEIVED")
            db.add(self.invoice)
        else:
            self.invoice = get_invoice(db, self.caller, self.tenant, invoice_id)
            if fields is not None and self.invoice.vendor_id is not None:
                proposed_vendor = fields.vendor_id or self.resolve_vendor(fields)
                if proposed_vendor is not None and proposed_vendor != self.invoice.vendor_id:
                    raise HTTPException(409, "Correction cannot substitute the invoice vendor")
            self.transition("RECEIVED")
            self.invoice.revision += 1
            existing = self.find_open_case()
            if existing is not None and existing.disputed:
                existing.revision = self.invoice.revision
                existing.review_key = None
            else:
                self.close_open_case("SUPERSEDED", existing)
            db.execute(delete(InvoiceLine).where(InvoiceLine.tenant_id == self.tenant,
                                                 InvoiceLine.invoice_id == invoice_id))
        invoice = self.invoice
        invoice.extraction = extraction.model_dump(mode="json")
        invoice.extraction_status = extraction.status
        document_ref = fields.source_document_ref if fields is not None else None
        if content is not None:
            document_hash = sha256(content).hexdigest()
            document_ref = f"pdf:{document_hash}"
        elif invoice_id is not None and invoice.source_document_ref and invoice.source_document_ref.startswith("pdf:"):
            if document_ref is None or document_ref == invoice.source_document_ref:
                document_ref = invoice.source_document_ref
                document_hash = invoice.document_fingerprint
                invoice.extraction["fields"]["source_document_ref"] = document_ref
            else:
                document_hash = None
        else:
            document_hash = None
        if document_hash is None and document_ref is not None and document_ref.startswith("pdf:"):
            raise HTTPException(422, "PDF evidence references must come from an upload to this invoice")
        if document_ref is None and fields is not None:
            document_ref = "json:" + fingerprint(fields.model_dump(mode="json"))
            invoice.extraction["fields"]["source_document_ref"] = document_ref
        invoice.source_document_ref = document_ref
        invoice.po_id = None
        for name in ("invoice_number", "invoice_date", "due_date", "currency", "subtotal_minor", "tax_minor",
                     "total_amount_minor"):
            setattr(invoice, name, getattr(fields, name) if fields is not None else None)
        if fields is None:
            invoice.normalized_number = None
            invoice.document_fingerprint = document_hash
            self.transition("HOLD")
        else:
            invoice.normalized_number = normalize_text(fields.invoice_number).replace(" ", "") or None
            po = self.associate(fields)
            invoice.document_fingerprint = document_hash or fingerprint({
                "vendor": str(invoice.vendor_id or fields.vendor_id or ""),
                "fields": fields.model_dump(mode="json", exclude={"source_document_ref", "vendor_id"}),
            })
            self.transition("EXTRACTED")
        db.flush()
        if content is not None and db.get(InvoiceDocument, (self.tenant, invoice.invoice_id, document_hash)) is None:
            db.add(InvoiceDocument(tenant_id=self.tenant, invoice_id=invoice.invoice_id,
                                   fingerprint=document_hash, content=content))
        if fields is None:
            case = self.open_case(["EXTRACTION_REVIEW_REQUIRED"], None)
            return self.result("HOLD", "PDF needs extraction review", case_id=case.case_id,
                               failure_codes=["EXTRACTION_REVIEW_REQUIRED"])
        order_lines = {line.line_number: line.po_line_id for line in po.lines} if po is not None else {}
        db.add_all(InvoiceLine(tenant_id=self.tenant, invoice_id=invoice.invoice_id,
                              po_line_id=order_lines.get(line.po_line_number), **line.model_dump()) for line in fields.lines)
        return self.result("ALLOW", "Invoice captured for validation")

    def store_pdf(self, content: bytes, invoice_id: UUID | None = None) -> InvoiceDecision:
        return self.store(extract_pdf(content, f"pdf:{sha256(content).hexdigest()}"),
                          content=content, invoice_id=invoice_id)

    def open_case(self, codes: list[str], review_key: str | None) -> InvoiceReviewCase:
        open_case = self.find_open_case()
        reason = ", ".join(codes)[:400]
        if open_case is not None and open_case.disputed:
            open_case.review_key = review_key
            return open_case
        if open_case is not None and open_case.review_key == review_key and open_case.reason == reason:
            return open_case
        if open_case is not None:
            self.close_open_case("SUPERSEDED", open_case)
        case = InvoiceReviewCase(tenant_id=self.tenant, invoice_id=self.invoice.invoice_id, reason=reason,
                                 status="OPEN", revision=self.invoice.revision, review_key=review_key,
                                 created_at=self.context.now)
        self.db.add(case)
        self.db.flush()
        return case

    def find_open_case(self):
        return self.db.scalar(scoped(InvoiceReviewCase, self.tenant).where(
            InvoiceReviewCase.invoice_id == self.invoice.invoice_id, InvoiceReviewCase.status == "OPEN",
        ))

    def close_open_case(self, status: str, case: InvoiceReviewCase | None = None) -> None:
        case = case or self.find_open_case()
        if case is not None:
            case.status = status
            case.resolved_at = self.context.now
            self.db.flush()

    def validate(self, invoice_id: UUID) -> InvoiceDecision:
        db, context = self.db, self.context
        self.invoice = invoice = get_invoice(db, self.caller, self.tenant, invoice_id)
        self.transition("PENDING_VALIDATION")
        extraction = ExtractionResult.model_validate(invoice.extraction)
        evidence = [invoice.source_document_ref] if invoice.source_document_ref is not None else []
        reviewer_key = None
        snapshot = {"invoice_extraction": invoice.extraction, "policy_configuration": context.version.configuration}
        vendor_version = None
        vendor_ids = []
        codes = []
        candidates = []
        duplicate = "NO_DUPLICATE_FOUND"
        policy = context.configuration
        if extraction.fields is None:
            codes.append("EXTRACTION_REVIEW_REQUIRED")
        else:
            po = self.associate(extraction.fields)
            vendor = check_vendor(db, invoice, policy, context.now)
            vendor_version, vendor_ids = vendor.version, vendor.evidence_ids
            evidence.extend(vendor.refs)
            codes.extend(vendor.failures)
            if invoice.normalized_number is None:
                codes.append("INVOICE_NUMBER_INVALID")
            lines = list(db.scalars(scoped(InvoiceLine, self.tenant).where(InvoiceLine.invoice_id == invoice_id)
                                   .order_by(InvoiceLine.po_line_number, InvoiceLine.invoice_line_id)))
            match_codes, receipts, mode = match_invoice(db, invoice, lines, po, policy, context.now)
            codes.extend(match_codes)
            evidence.extend(receipt.evidence_ref for receipt in receipts)
            candidates = [match.model_dump(mode="json") for match in duplicate_candidates(db, invoice, policy)]
            if any(match["classification"] == "CONFIRMED_DUPLICATE" for match in candidates):
                duplicate = "CONFIRMED_DUPLICATE"
                codes.append(duplicate)
            elif candidates:
                duplicate = "POSSIBLE_DUPLICATE"
            snapshot.update(
                matching_mode=mode, vendor_policy_version_id=vendor.policy_version,
                vendor_evidence_ids=[str(evidence_id) for evidence_id in vendor_ids],
                purchase_order=PurchaseOrderRead.model_validate(po).model_dump(mode="json") if po is not None else None,
                receipts=[ReceiptRead.model_validate(row).model_dump(mode="json") for row in receipts],
            )
            reviewer_key = fingerprint({"revision": invoice.revision, "policy": str(context.version.id),
                                        "verification_version": vendor_version, "evidence": snapshot,
                                        "candidates": candidates, "failure_codes": codes})
            if duplicate == "POSSIBLE_DUPLICATE" or policy.require_reviewer:
                cleared = db.scalar(scoped(InvoiceReviewCase, self.tenant).where(
                    InvoiceReviewCase.invoice_id == invoice_id, InvoiceReviewCase.review_key == reviewer_key,
                    InvoiceReviewCase.status == "CLEARED",
                ).limit(1))
                if cleared is None:
                    codes.append("POSSIBLE_DUPLICATE" if duplicate == "POSSIBLE_DUPLICATE" else "REVIEWER_REQUIRED")
        changes = db.scalar(scoped(InvoiceReviewCase, self.tenant).where(
            InvoiceReviewCase.invoice_id == invoice_id, InvoiceReviewCase.revision == invoice.revision,
            InvoiceReviewCase.status == "CHANGES_REQUESTED",
        ).limit(1))
        if changes is not None:
            codes.append("CORRECTION_REQUIRED")
        open_case = self.find_open_case()
        if open_case is not None and open_case.disputed:
            codes.append("MANUAL_DISPUTE_UNRESOLVED")
        if duplicate == "CONFIRMED_DUPLICATE":
            status = "REJECTED"
        elif DISPUTE_CODES.intersection(codes):
            status = "DISPUTED"
        else:
            status = "HOLD" if codes else "VALIDATED"
        self.transition(status)
        invoice.validation_version += 1
        evidence = list(dict.fromkeys(evidence))
        validation = InvoiceValidation(tenant_id=self.tenant, invoice_id=invoice_id, policy_version_id=context.version.id,
                                       vendor_verification_version=vendor_version, result=status, failure_codes=codes,
                                       evidence_refs=evidence, duplicate_classification=duplicate, duplicate_candidates=candidates,
                                       trace_id=self.trace, validated_at=context.now, validation_version=invoice.validation_version,
                                       revision=invoice.revision, snapshot=snapshot)
        db.add(validation)
        if status in ("VALIDATED", "REJECTED"):
            self.close_open_case("RESOLVED")
            case_id = None
        elif changes is not None and open_case is None:
            case_id = changes.case_id
        else:
            case_id = self.open_case(codes, reviewer_key).case_id
        db.flush()
        return self.result({"VALIDATED": "ALLOW", "REJECTED": "REJECT"}.get(status, "HOLD"),
                           "Invoice validated" if not codes else ", ".join(codes),
                           validation_id=validation.validation_id, vendor_verification_version=vendor_version,
                           evidence_ids=vendor_ids, evidence_refs=evidence, case_id=case_id, failure_codes=codes,
                           duplicate_classification=duplicate)

    def review(self, case_id: UUID, body: ReviewInput) -> InvoiceDecision:
        case = require_record(self.db, InvoiceReviewCase, self.tenant, case_id, "Invoice review case")
        self.invoice = get_invoice(self.db, self.caller, self.tenant, case.invoice_id)
        if case.status != "OPEN" or case.revision != self.invoice.revision:
            raise HTTPException(409, "Review case is no longer current")
        if body.decision == "REJECT":
            self.transition("REJECTED")
        elif body.decision == "DISPUTE":
            self.transition("DISPUTED")
            case.disputed = True
        elif body.decision == "REQUEST_CORRECTION":
            self.transition("HOLD")
        case.assigned_reviewer = self.caller.id
        case.resolution = body.reason
        if body.decision != "DISPUTE":
            self.close_open_case({"REJECT": "REJECTED", "REQUEST_CORRECTION": "CHANGES_REQUESTED",
                                  "AUTHORIZE_RETRY": "CLEARED"}[body.decision], case)
        last = self.db.scalar(invoice_validations(self.invoice).limit(1))
        details = {}
        if last is not None and last.revision == self.invoice.revision:
            details = {"validation_id": last.validation_id, "vendor_verification_version": last.vendor_verification_version,
                       "failure_codes": last.failure_codes, "evidence_refs": last.evidence_refs}
        return self.result("REJECT" if body.decision == "REJECT" else "HOLD",
                           "Reviewer decision recorded", case_id=case_id, **details)
