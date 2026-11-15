from decimal import Decimal, ROUND_HALF_UP
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from backend.app.models.invoices import GoodsReceipt, GoodsReceiptLine, PurchaseOrder, PurchaseOrderLine
from backend.app.schemas.invoices import InvoiceDecision, PurchaseOrderInput, ReceiptInput
from backend.app.services.gateway import ExecutionContext
from backend.app.services.vendors import get_vendor


def rounded_minor(amount: Decimal) -> int:
    return int(amount.to_integral_value(rounding=ROUND_HALF_UP))


def create_order(db: Session, tenant: str, body: PurchaseOrderInput, context: ExecutionContext, trace: str):
    get_vendor(db, tenant, body.vendor_id)
    if db.scalar(select(PurchaseOrder.po_id).where(PurchaseOrder.tenant_id == tenant,
                                                 PurchaseOrder.po_number == body.po_number)) is not None:
        raise HTTPException(409, "Purchase order number already exists")
    if len({line.line_number for line in body.lines}) != len(body.lines):
        raise HTTPException(422, "Purchase order line numbers must be unique")
    if body.issued_at > context.now or (body.expected_delivery_date is not None
                                        and body.expected_delivery_date < body.issued_at.date()):
        raise HTTPException(422, "Invalid purchase order dates")
    if sum(line.line_total_minor for line in body.lines) != body.authorized_amount_minor or any(
        rounded_minor(line.quantity_ordered * line.unit_price_minor) + line.tax_amount_minor != line.line_total_minor
        for line in body.lines
    ):
        raise HTTPException(422, "Purchase order amounts do not reconcile")
    order = PurchaseOrder(tenant_id=tenant, **body.model_dump(exclude={"lines"}), status="AUTHORIZED",
                          created_at=context.now, updated_at=context.now)
    order.lines = [PurchaseOrderLine(tenant_id=tenant, **line.model_dump()) for line in body.lines]
    db.add(order)
    db.flush()
    return InvoiceDecision(decision="ALLOW", executed=True, reason="Purchase order authorized", trace_id=trace,
                           po_id=order.po_id)


def create_receipt(db: Session, tenant: str, actor: str, body: ReceiptInput, context: ExecutionContext, trace: str):
    po = db.get(PurchaseOrder, (tenant, body.po_id))
    if po is None:
        raise HTTPException(404, "Purchase order not found")
    if po.status != "AUTHORIZED":
        raise HTTPException(409, "Purchase order is not authorized")
    if not po.issued_at <= body.received_at <= context.now:
        raise HTTPException(422, "Receipt date must fall between purchase order issuance and the present")
    if db.scalar(select(GoodsReceipt.receipt_id).where(
        GoodsReceipt.tenant_id == tenant,
        or_(GoodsReceipt.receipt_number == body.receipt_number,
            (GoodsReceipt.po_id == body.po_id) & (GoodsReceipt.evidence_ref == body.evidence_ref)),
    ).limit(1)) is not None:
        raise HTTPException(409, "Receipt number or purchase order evidence already exists")
    references = {line.po_line_id for line in body.lines}
    if len(references) != len(body.lines) or references - {line.po_line_id for line in po.lines}:
        raise HTTPException(422, "Receipt must reference distinct lines on its purchase order")
    if any(line.quantity_accepted > line.quantity_received for line in body.lines):
        raise HTTPException(422, "Accepted quantity exceeds received quantity")
    receipt = GoodsReceipt(tenant_id=tenant, **body.model_dump(exclude={"lines"}), status="PENDING", created_by=actor)
    receipt.lines = [GoodsReceiptLine(tenant_id=tenant, po_id=po.po_id, **line.model_dump()) for line in body.lines]
    db.add(receipt)
    db.flush()
    return InvoiceDecision(decision="ALLOW", executed=True, reason="Receipt recorded for verification",
                           trace_id=trace, receipt_id=receipt.receipt_id, po_id=receipt.po_id,
                           evidence_refs=[receipt.evidence_ref])


def verify_receipt(db: Session, tenant: str, actor: str, receipt_id: UUID, context: ExecutionContext, trace: str):
    receipt = db.get(GoodsReceipt, (tenant, receipt_id))
    if receipt is None:
        raise HTTPException(404, "Receipt not found")
    if receipt.created_by == actor:
        raise HTTPException(403, "Receipt requires an independent verifier")
    po = db.get(PurchaseOrder, (tenant, receipt.po_id))
    if po.status != "AUTHORIZED":
        raise HTTPException(409, "Purchase order is not authorized")
    changed = receipt.status != "VERIFIED"
    if changed:
        accepted = dict(db.execute(select(GoodsReceiptLine.po_line_id, func.sum(GoodsReceiptLine.quantity_accepted))
            .join(GoodsReceipt, (GoodsReceipt.tenant_id == GoodsReceiptLine.tenant_id)
                  & (GoodsReceipt.receipt_id == GoodsReceiptLine.receipt_id))
            .where(GoodsReceipt.tenant_id == tenant, GoodsReceipt.po_id == po.po_id, GoodsReceipt.status == "VERIFIED")
            .group_by(GoodsReceiptLine.po_line_id)).all())
        ordered = {line.po_line_id: line.quantity_ordered for line in po.lines}
        if any(accepted.get(line.po_line_id, 0) + line.quantity_accepted
               > ordered[line.po_line_id] + context.configuration.receipt_overdelivery_quantity for line in receipt.lines):
            raise HTTPException(409, "Accepted receipts exceed the allowed purchase order overdelivery")
        receipt.status = "VERIFIED"
        receipt.verified_by = actor
        receipt.verified_at = context.now
    return InvoiceDecision(decision="ALLOW", executed=changed, reason="Receipt verified", trace_id=trace,
                           receipt_id=receipt.receipt_id, po_id=receipt.po_id, evidence_refs=[receipt.evidence_ref])
