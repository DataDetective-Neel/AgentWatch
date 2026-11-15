from collections.abc import Callable
from hashlib import sha256
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from backend.app.api.vendors import IdempotencyKey, Limit, Offset
from backend.app.core.database import Database
from backend.app.core.security import COMPANY_ADMIN, INVOICE_REVIEWER, RECEIPT_VERIFIER, Caller, Identity
from backend.app.models.invoices import GoodsReceipt, Invoice, InvoiceDocument, InvoiceReviewCase, InvoiceValidation, PurchaseOrder
from backend.app.schemas.invoices import (
    DuplicateCandidate, ExtractionResult, InvoiceDecision, InvoiceInput, InvoiceRead, InvoiceReviewDetail,
    InvoiceReviewRead, PurchaseOrderInput, PurchaseOrderRead, ReceiptInput, ReceiptRead, ReviewInput, Status,
    ValidatedInvoiceRead, ValidationRead,
)
from backend.app.schemas.policies import Identifier
from backend.app.services.gateway import Gateway, Operation, Permission
from backend.app.services.invoice_extraction import MAX_PDF_BYTES
from backend.app.services.invoices import (
    InvoiceWorkflow, get_invoice, invoice_read, invoice_validations, require_record, scoped,
)
from backend.app.services.procurement import create_order, create_receipt, verify_receipt
from backend.app.services.policies import lock_tenant


router = APIRouter(tags=["invoices and procurement"])
AGENT = Permission(agent_kind="invoice")
ADMIN = Permission(human_role=COMPANY_ADMIN)
VERIFIER = Permission(human_role=RECEIPT_VERIFIER)
REVIEWER = Permission(human_role=INVOICE_REVIEWER)
WRITE_ERRORS = dict.fromkeys((403, 404, 409, 503), {"model": InvoiceDecision})
PDF_BODY = {"requestBody": {"required": True, "content": {"application/pdf": {"schema": {
    "type": "string", "format": "binary",
}}}}}


class InvoiceGateway:
    def __init__(self, tenant_id: Identifier, caller: Caller, db: Database, request: Request, response: Response):
        self.gateway = Gateway(db, caller, tenant_id, request.state.trace_id)
        self.db, self.caller, self.tenant = db, caller, tenant_id
        self.trace, self.response = request.state.trace_id, response

    def run(self, action: str, permission: Permission, key: str, payload: object,
            handle: Callable[[InvoiceWorkflow], InvoiceDecision], *, created: bool = False,
            subject: dict | None = None, note: str | None = None) -> InvoiceDecision:
        workflow = None

        def evaluate(context):
            nonlocal workflow
            workflow = InvoiceWorkflow(self.db, self.caller, context, self.trace)
            return handle(workflow)

        def agent_id():
            return workflow.invoice.submitted_by if workflow is not None and workflow.invoice is not None else None

        status, result = self.gateway.execute(
            Operation("invoice", action, permission), InvoiceDecision, evaluate,
            idempotency_key=key, payload=payload, success_status=201 if created else 200,
            subject_agent=agent_id, audit_note=note, audit_subject=subject,
        )
        self.response.status_code = status
        return result


Write = Annotated[InvoiceGateway, Depends()]


def require_invoice_reader(caller: Caller, tenant_id: Identifier):
    caller.require_tenant(tenant_id)
    if caller.kind == "agent" and not AGENT.allows(caller):
        raise HTTPException(403, "Invoice access denied")
    return caller


def require_invoice_reviewer(caller: Caller, tenant_id: Identifier):
    caller.require_tenant(tenant_id)
    if not REVIEWER.allows(caller):
        raise HTTPException(403, "Invoice reviewer required")
    return caller


Reader = Annotated[Identity, Depends(require_invoice_reader)]
Reviewer = Annotated[Identity, Depends(require_invoice_reviewer)]


@router.post("/invoices", status_code=201, responses=WRITE_ERRORS)
def submit_invoice(body: InvoiceInput, key: IdempotencyKey, gateway: Write) -> InvoiceDecision:
    return gateway.run("INVOICE_SUBMIT", AGENT, key, body.model_dump(mode="json"),
                       lambda workflow: workflow.store(ExtractionResult(status="EXTRACTED", fields=body)), created=True)


async def read_pdf(request: Request) -> bytes:
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/pdf":
        raise HTTPException(415, "Send PDF evidence as application/pdf")
    buffer = bytearray()
    try:
        async for chunk in request.stream():
            if len(buffer) + len(chunk) > MAX_PDF_BYTES:
                raise HTTPException(413, "PDF exceeds 5 MiB")
            buffer.extend(chunk)
    except ClientDisconnect as exc:
        raise HTTPException(400, "PDF upload was interrupted") from exc
    if not buffer:
        raise HTTPException(422, "PDF evidence is empty")
    return bytes(buffer)


@router.post("/invoices/pdf", status_code=201, responses=WRITE_ERRORS, openapi_extra=PDF_BODY)
async def upload_invoice(request: Request, key: IdempotencyKey, gateway: Write) -> InvoiceDecision:
    content = await read_pdf(request)
    return await run_in_threadpool(gateway.run, "INVOICE_UPLOAD_PDF", AGENT, key, sha256(content).hexdigest(),
                                   lambda workflow: workflow.store_pdf(content), created=True)


@router.put("/invoices/{invoice_id}/correction/pdf", responses=WRITE_ERRORS, openapi_extra=PDF_BODY)
async def correct_invoice_pdf(invoice_id: UUID, request: Request, key: IdempotencyKey, gateway: Write) -> InvoiceDecision:
    content = await read_pdf(request)
    return await run_in_threadpool(gateway.run, "INVOICE_CORRECT_PDF", AGENT, key,
                                   [str(invoice_id), sha256(content).hexdigest()],
                                   lambda workflow: workflow.store_pdf(content, invoice_id),
                                   subject={"invoice_id": invoice_id})


@router.put("/invoices/{invoice_id}/correction", responses=WRITE_ERRORS)
def correct_invoice(invoice_id: UUID, body: InvoiceInput, key: IdempotencyKey, gateway: Write) -> InvoiceDecision:
    return gateway.run("INVOICE_CORRECT", AGENT, key, [str(invoice_id), body.model_dump(mode="json")],
                       lambda workflow: workflow.store(ExtractionResult(status="EXTRACTED", fields=body),
                                                       invoice_id=invoice_id), subject={"invoice_id": invoice_id})


@router.post("/invoices/{invoice_id}/validation", responses=WRITE_ERRORS)
def validate_invoice(invoice_id: UUID, key: IdempotencyKey, gateway: Write) -> InvoiceDecision:
    return gateway.run("INVOICE_VALIDATE", AGENT, key, str(invoice_id), lambda workflow: workflow.validate(invoice_id),
                       subject={"invoice_id": invoice_id})


@router.get("/invoices")
def list_invoices(tenant_id: Identifier, caller: Reader, db: Database, status: Status | None = None,
                  limit: Limit = 100, offset: Offset = 0) -> list[InvoiceRead]:
    query = scoped(Invoice, tenant_id)
    if caller.kind == "agent":
        query = query.where(Invoice.submitted_by == caller.id)
    if status is not None:
        query = query.where(Invoice.status == status)
    rows = db.scalars(query.order_by(Invoice.created_at.desc(), Invoice.invoice_id).limit(limit).offset(offset))
    return [invoice_read(db, invoice) for invoice in rows]


@router.get("/invoices/{invoice_id}")
def read_invoice(tenant_id: Identifier, invoice_id: UUID, caller: Reader, db: Database) -> InvoiceRead:
    return invoice_read(db, get_invoice(db, caller, tenant_id, invoice_id))


@router.get("/invoices/{invoice_id}/validated")
def current_validation(tenant_id: Identifier, invoice_id: UUID, caller: Caller, db: Database) -> ValidatedInvoiceRead:
    caller.require_tenant(tenant_id)
    if caller.kind == "agent" and caller.agent_kind not in {"invoice", "payment"}:
        raise HTTPException(403, "Invoice validation access denied")
    lock_tenant(db, tenant_id)
    invoice = (require_record(db, Invoice, tenant_id, invoice_id, "Invoice") if caller.agent_kind == "payment"
               else get_invoice(db, caller, tenant_id, invoice_id))
    current = invoice_read(db, invoice)
    if not current.validation_current:
        raise HTTPException(409, "Invoice has no current successful validation")
    validation = db.scalar(invoice_validations(invoice).limit(1))
    return ValidatedInvoiceRead(invoice=current, validation=ValidationRead.model_validate(validation))


@router.get("/invoices/{invoice_id}/extraction")
def invoice_extraction(tenant_id: Identifier, invoice_id: UUID, caller: Reader, db: Database) -> ExtractionResult:
    return ExtractionResult.model_validate(get_invoice(db, caller, tenant_id, invoice_id).extraction)


@router.get("/invoices/{invoice_id}/documents/{digest}", response_class=Response)
def invoice_document(tenant_id: Identifier, invoice_id: UUID, digest: str, caller: Reviewer, db: Database):
    document = db.get(InvoiceDocument, (tenant_id, invoice_id, digest))
    if document is None:
        raise HTTPException(404, "Invoice PDF evidence not found")
    return Response(document.content, media_type="application/pdf", headers={
        "Content-Disposition": 'attachment; filename="invoice-evidence.pdf"',
        "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store",
    })


@router.get("/invoices/{invoice_id}/validation-history")
def validation_history(tenant_id: Identifier, invoice_id: UUID, caller: Reader, db: Database,
                       limit: Limit = 100, offset: Offset = 0) -> list[ValidationRead]:
    invoice = get_invoice(db, caller, tenant_id, invoice_id)
    return [ValidationRead.model_validate(row) for row in db.scalars(invoice_validations(invoice).limit(limit).offset(offset))]


@router.get("/invoices/{invoice_id}/duplicate-candidates")
def invoice_duplicates(tenant_id: Identifier, invoice_id: UUID, caller: Reader, db: Database) -> list[DuplicateCandidate]:
    invoice = get_invoice(db, caller, tenant_id, invoice_id)
    last = db.scalar(invoice_validations(invoice).limit(1))
    return last.duplicate_candidates if last is not None and last.revision == invoice.revision else []


@router.get("/invoice-review-cases")
def invoice_cases(tenant_id: Identifier, caller: Reviewer, db: Database,
                  status: Literal["OPEN", "SUPERSEDED", "CLEARED", "CHANGES_REQUESTED", "REJECTED", "RESOLVED"] = "OPEN",
                  limit: Limit = 100, offset: Offset = 0) -> list[InvoiceReviewRead]:
    query = scoped(InvoiceReviewCase, tenant_id).where(InvoiceReviewCase.status == status)
    return [InvoiceReviewRead.model_validate(row) for row in db.scalars(query.order_by(
        InvoiceReviewCase.created_at.desc(), InvoiceReviewCase.case_id).limit(limit).offset(offset))]


@router.get("/invoice-review-cases/{case_id}")
def invoice_case(tenant_id: Identifier, case_id: UUID, caller: Reviewer, db: Database) -> InvoiceReviewDetail:
    case = require_record(db, InvoiceReviewCase, tenant_id, case_id, "Invoice review case")
    invoice = get_invoice(db, caller, tenant_id, case.invoice_id)
    last = db.scalar(invoice_validations(invoice).where(InvoiceValidation.revision == case.revision).limit(1))
    po = db.get(PurchaseOrder, (tenant_id, invoice.po_id)) if invoice.po_id is not None else None
    receipts = [] if po is None else db.scalars(scoped(GoodsReceipt, tenant_id).where(
        GoodsReceipt.po_id == po.po_id).order_by(GoodsReceipt.received_at, GoodsReceipt.receipt_id))
    return InvoiceReviewDetail(
        **InvoiceReviewRead.model_validate(case).model_dump(), invoice=invoice_read(db, invoice),
        validation=ValidationRead.model_validate(last) if last is not None else None,
        purchase_order=PurchaseOrderRead.model_validate(po) if po is not None else None,
        receipts=[ReceiptRead.model_validate(row) for row in receipts],
    )


@router.post("/invoice-review-cases/{case_id}/decision", responses=WRITE_ERRORS)
def decide_invoice_case(case_id: UUID, body: ReviewInput, key: IdempotencyKey, gateway: Write) -> InvoiceDecision:
    return gateway.run("INVOICE_REVIEW_DECISION", REVIEWER, key, [str(case_id), body.model_dump(mode="json")],
                       lambda workflow: workflow.review(case_id, body), subject={"case_id": case_id}, note=body.reason)


@router.post("/purchase-orders", status_code=201, responses=WRITE_ERRORS)
def authorize_purchase_order(body: PurchaseOrderInput, key: IdempotencyKey, gateway: Write) -> PurchaseOrderRead | InvoiceDecision:
    result = gateway.run("PURCHASE_ORDER_CREATE", ADMIN, key, body.model_dump(mode="json"),
                         lambda workflow: create_order(workflow.db, workflow.tenant, body, workflow.context, workflow.trace),
                         created=True)
    if result.po_id is None:
        return result
    return PurchaseOrderRead.model_validate(gateway.db.get(PurchaseOrder, (gateway.tenant, result.po_id)))


@router.get("/purchase-orders/{po_id}")
def purchase_order(tenant_id: Identifier, po_id: UUID, caller: Reader, db: Database) -> PurchaseOrderRead:
    return PurchaseOrderRead.model_validate(require_record(db, PurchaseOrder, tenant_id, po_id, "Purchase order"))


@router.post("/goods-receipts", status_code=201, responses=WRITE_ERRORS)
def record_goods_receipt(body: ReceiptInput, key: IdempotencyKey, gateway: Write) -> InvoiceDecision:
    return gateway.run("GOODS_RECEIPT_CREATE", ADMIN, key, body.model_dump(mode="json"),
                       lambda workflow: create_receipt(workflow.db, workflow.tenant, workflow.caller.id,
                                                       body, workflow.context, workflow.trace), created=True)


@router.get("/goods-receipts/{receipt_id}")
def goods_receipt(tenant_id: Identifier, receipt_id: UUID, caller: Reader, db: Database) -> ReceiptRead:
    return ReceiptRead.model_validate(require_record(db, GoodsReceipt, tenant_id, receipt_id, "Goods receipt"))


@router.post("/goods-receipts/{receipt_id}/verification", responses=WRITE_ERRORS)
def attest_goods_receipt(receipt_id: UUID, key: IdempotencyKey, gateway: Write) -> InvoiceDecision:
    return gateway.run("GOODS_RECEIPT_VERIFY", VERIFIER, key, str(receipt_id),
                       lambda workflow: verify_receipt(workflow.db, workflow.tenant, workflow.caller.id,
                                                       receipt_id, workflow.context, workflow.trace),
                       subject={"receipt_id": receipt_id})
