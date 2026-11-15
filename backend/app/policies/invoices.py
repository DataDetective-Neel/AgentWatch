from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.orm import Session, selectinload

from backend.app.models.invoices import GoodsReceipt, Invoice, InvoiceLine, PurchaseOrder
from backend.app.models.vendors import Vendor, VendorAlias, VendorReviewCase
from backend.app.schemas.invoices import DuplicateCandidate, InvoicePolicy
from backend.app.services.policies import active_version, policy_configuration
from backend.app.services.vendor_duplicates import normalize_text
from backend.app.services.vendors import current_vendor_evidence, trusted_bank


@dataclass
class VendorCheck:
    failures: list[str]
    version: int | None = None
    policy_version: str | None = None
    evidence_ids: list[UUID] = field(default_factory=list)
    refs: list[str] = field(default_factory=list)


def check_vendor(db: Session, invoice: Invoice, policy: InvoicePolicy, now: datetime) -> VendorCheck:
    vendor = db.get(Vendor, (invoice.tenant_id, invoice.vendor_id)) if invoice.vendor_id else None
    if vendor is None:
        return VendorCheck(["VENDOR_NOT_RESOLVED"])
    result = VendorCheck([], vendor.verification_version)
    if vendor.status != "ACTIVE":
        result.failures.append("VENDOR_NOT_ACTIVE")
    fields = invoice.extraction["fields"]
    aliases = set(db.scalars(select(VendorAlias.normalized_name).where(
        VendorAlias.tenant_id == invoice.tenant_id, VendorAlias.vendor_id == vendor.vendor_id,
    )))
    if (normalize_text(fields["supplier_name"]) not in aliases | {vendor.normalized_name}
            or fields["gstin"] is not None and fields["gstin"] != vendor.gstin
            or fields["vendor_id"] is not None and UUID(fields["vendor_id"]) != vendor.vendor_id):
        result.failures.append("VENDOR_IDENTITY_MISMATCH")
    if db.scalar(select(VendorReviewCase.case_id).where(
        VendorReviewCase.tenant_id == invoice.tenant_id, VendorReviewCase.vendor_id == vendor.vendor_id,
        VendorReviewCase.verification_version == vendor.verification_version,
        VendorReviewCase.status.in_(("OPEN", "CHANGES_REQUESTED")),
    ).limit(1)) is not None:
        result.failures.append("VENDOR_REVIEW_UNRESOLVED")
    version = active_version(db, invoice.tenant_id, "vendor")
    try:
        vendor_policy = policy_configuration(version) if version is not None else None
    except HTTPException:
        vendor_policy = None
    if vendor_policy is None:
        result.failures.append("VENDOR_POLICY_UNAVAILABLE")
        return result
    result.policy_version = str(version.id)
    required = {"IDENTITY", "REGISTRATION"}
    if policy.require_bank_verification or "bank_verified" in vendor_policy.mandatory_controls:
        required.add("BANK")
    evidence = current_vendor_evidence(db, vendor)
    if "reviewer_clearance" in vendor_policy.mandatory_controls:
        clearance = db.scalar(select(VendorReviewCase.case_id).where(
            VendorReviewCase.tenant_id == invoice.tenant_id, VendorReviewCase.vendor_id == vendor.vendor_id,
            VendorReviewCase.verification_version == vendor.verification_version,
            VendorReviewCase.status == "APPROVED",
            VendorReviewCase.policy_version_id == version.id,
        ).limit(1))
        if clearance is None:
            result.failures.append("VENDOR_REVIEW_UNRESOLVED")
    for kind in sorted(required):
        row = evidence.get(kind)
        if row is not None:
            result.evidence_ids.append(row.evidence_id)
            result.refs.append(row.storage_reference)
        if (row is None or row.verification_status != "VERIFIED"
                or not timedelta(0) <= now - row.verified_at <= timedelta(days=policy.vendor_verification_max_age_days)
                or kind == "BANK" and not trusted_bank(db, row)):
            if "VENDOR_VERIFICATION_MISSING_OR_STALE" not in result.failures:
                result.failures.append("VENDOR_VERIFICATION_MISSING_OR_STALE")
    return result


def duplicate_candidates(db: Session, invoice: Invoice, policy: InvoicePolicy) -> list[DuplicateCandidate]:
    same_number = (Invoice.vendor_id == invoice.vendor_id) & (Invoice.normalized_number == invoice.normalized_number)
    same_doc = Invoice.document_fingerprint == invoice.document_fingerprint
    window = policy.possible_duplicate_date_window_days
    first = date.fromordinal(max(date.min.toordinal(), invoice.invoice_date.toordinal() - window))
    last = date.fromordinal(min(date.max.toordinal(), invoice.invoice_date.toordinal() + window))
    same_context = ((Invoice.vendor_id == invoice.vendor_id) & (Invoice.po_id == invoice.po_id)
                    & Invoice.invoice_date.between(first, last) & (Invoice.total_amount_minor == invoice.total_amount_minor))
    criteria = [same_doc]
    if invoice.vendor_id is not None and invoice.normalized_number is not None:
        criteria.append(same_number)
    if invoice.vendor_id is not None and invoice.po_id is not None:
        criteria.append((Invoice.status != "REJECTED") & same_context)
    other = db.scalars(select(Invoice).where(
        Invoice.tenant_id == invoice.tenant_id, Invoice.invoice_id != invoice.invoice_id,
        or_(*criteria),
        or_(Invoice.status == "VALIDATED", Invoice.created_at < invoice.created_at,
            (Invoice.created_at == invoice.created_at) & (Invoice.invoice_id < invoice.invoice_id)),
    ).order_by(Invoice.created_at, Invoice.invoice_id))
    matches = []
    for candidate in other:
        signals = []
        if candidate.document_fingerprint == invoice.document_fingerprint:
            signals.append("SOURCE_FINGERPRINT")
        if (invoice.vendor_id is not None and candidate.vendor_id == invoice.vendor_id
                and candidate.normalized_number == invoice.normalized_number and invoice.normalized_number):
            signals.append("VENDOR_INVOICE_NUMBER")
        confirmed = bool(signals)
        if (candidate.status != "REJECTED" and invoice.po_id is not None and candidate.vendor_id == invoice.vendor_id
                and candidate.po_id == invoice.po_id and first <= candidate.invoice_date <= last
                and candidate.total_amount_minor == invoice.total_amount_minor):
            signals.append("VENDOR_PO_DATE_AMOUNT")
        matches.append(DuplicateCandidate(invoice_id=candidate.invoice_id,
                                          classification="CONFIRMED_DUPLICATE" if confirmed else "POSSIBLE_DUPLICATE",
                                          signals=signals))
    return matches


def verified_receipts(db: Session, tenant: str, po_id: UUID) -> list[GoodsReceipt]:
    return list(db.scalars(select(GoodsReceipt).where(
        GoodsReceipt.tenant_id == tenant, GoodsReceipt.po_id == po_id, GoodsReceipt.status == "VERIFIED",
    ).options(selectinload(GoodsReceipt.lines)).order_by(GoodsReceipt.receipt_id)))


def payment_failures(invoice: Invoice, policy: InvoicePolicy, now: datetime) -> list[str]:
    today = now.astimezone(UTC).date()
    failures = []
    if invoice.currency not in policy.allowed_currencies:
        failures.append("CURRENCY_NOT_ALLOWED")
    if not 0 <= (today - invoice.invoice_date).days <= policy.max_invoice_age_days:
        failures.append("INVOICE_DATE_OUTSIDE_POLICY")
    if invoice.due_date < invoice.invoice_date:
        failures.append("DUE_DATE_PRECEDES_INVOICE")
    return failures


def match_invoice(db: Session, invoice: Invoice, lines: list[InvoiceLine], po: PurchaseOrder | None,
                  policy: InvoicePolicy, now: datetime, *, link_lines: bool = True):
    failures = set(payment_failures(invoice, policy, now))
    tolerance = policy.rounding_tolerance_minor
    line_subtotal = 0
    for line in lines:
        net = round_positive(Fraction(line.quantity) * line.unit_price_minor)
        line_subtotal += net
        if abs(net + line.tax_minor - line.line_total_minor) > tolerance:
            failures.add("LINE_TOTAL_MISMATCH")
    if abs(sum(line.tax_minor for line in lines) - invoice.tax_minor) > policy.tax_variance_minor:
        failures.add("INVOICE_TAX_MISMATCH")
    if (abs(invoice.subtotal_minor + invoice.tax_minor - invoice.total_amount_minor) > tolerance
            or abs(sum(line.line_total_minor for line in lines) - invoice.total_amount_minor) > tolerance
            or abs(line_subtotal - invoice.subtotal_minor) > tolerance):
        failures.add("INVOICE_TOTAL_MISMATCH")
    if po is None:
        return sorted(failures | {"PO_NOT_FOUND"}), [], None
    if po.vendor_id != invoice.vendor_id:
        failures.add("PO_VENDOR_MISMATCH")
    if po.status != "AUTHORIZED" or po.issued_at > now:
        failures.add("PO_NOT_AUTHORIZED")
    if invoice.currency != po.currency:
        failures.add("PO_CURRENCY_MISMATCH")
    if invoice.invoice_date < po.issued_at.astimezone(UTC).date():
        failures.add("INVOICE_PREDATES_PO")
    if abs((invoice.due_date - invoice.invoice_date).days - po.payment_terms_days) > policy.due_date_variance_days:
        failures.add("DUE_DATE_MISMATCH")

    receipts = verified_receipts(db, invoice.tenant_id, po.po_id)
    two_way = po.category in policy.two_way_categories
    if not two_way and not receipts:
        failures.add("RECEIPT_REQUIRED")
    accepted = defaultdict(Decimal)
    for receipt in receipts:
        for line in receipt.lines:
            accepted[line.po_line_id] += line.quantity_accepted

    prior = select(Invoice.invoice_id).where(
        Invoice.tenant_id == invoice.tenant_id, Invoice.po_id == po.po_id,
        Invoice.status == "VALIDATED", Invoice.invoice_id != invoice.invoice_id,
    )
    prior_total = sum(db.scalars(select(Invoice.total_amount_minor).where(Invoice.invoice_id.in_(prior),
                                                                         Invoice.tenant_id == invoice.tenant_id)))
    if prior_total + invoice.total_amount_minor > po.authorized_amount_minor:
        failures.add("PO_AMOUNT_EXCEEDED")
    quantities = defaultdict(Decimal)
    amounts = defaultdict(int)
    for row in db.scalars(select(InvoiceLine).where(InvoiceLine.tenant_id == invoice.tenant_id,
                                                    InvoiceLine.invoice_id.in_(prior))):
        quantities[row.po_line_id] += row.quantity
        amounts[row.po_line_id] += row.line_total_minor
    ordered = {line.line_number: line for line in po.lines}
    supported_amount = 0
    for target in po.lines:
        cap = target.quantity_ordered if two_way else min(target.quantity_ordered, accepted[target.po_line_id])
        supported_amount += round_positive(Fraction(target.line_total_minor) * Fraction(cap) / Fraction(target.quantity_ordered))
    if receipts and not two_way and prior_total + invoice.total_amount_minor > supported_amount:
        failures.add("RECEIPT_AMOUNT_EXCEEDED")
    seen = set()
    for line in lines:
        target = ordered.get(line.po_line_number)
        if target is None:
            failures.add("PO_LINE_NOT_FOUND")
            continue
        if link_lines:
            line.po_line_id = target.po_line_id
        elif line.po_line_id != target.po_line_id:
            failures.add("PO_LINE_BINDING_CHANGED")
        if line.po_line_number in seen:
            failures.add("REPEATED_INVOICE_LINE")
        seen.add(line.po_line_number)
        if abs(line.unit_price_minor - target.unit_price_minor) > policy.unit_price_variance_minor:
            failures.add("UNIT_PRICE_MISMATCH")
        fraction = Fraction(line.quantity) / Fraction(target.quantity_ordered)
        expected_tax = round_positive(target.tax_amount_minor * fraction)
        if abs(line.tax_minor - expected_tax) > policy.tax_variance_minor:
            failures.add("LINE_TAX_MISMATCH")
        quantities[target.po_line_id] += line.quantity
        amounts[target.po_line_id] += line.line_total_minor
        if quantities[target.po_line_id] > target.quantity_ordered:
            failures.add("PO_QUANTITY_EXCEEDED")
        if receipts and not two_way and quantities[target.po_line_id] > accepted[target.po_line_id]:
            failures.add("RECEIPT_QUANTITY_EXCEEDED")
        cap = target.quantity_ordered if two_way else min(target.quantity_ordered, accepted[target.po_line_id])
        max_amount = round_positive(Fraction(target.line_total_minor) * Fraction(cap) / Fraction(target.quantity_ordered))
        if (two_way or receipts) and amounts[target.po_line_id] > max_amount:
            failures.add("PO_LINE_AMOUNT_EXCEEDED" if two_way else "RECEIPT_LINE_AMOUNT_EXCEEDED")
    return sorted(failures), receipts, "TWO_WAY" if two_way else "THREE_WAY"


def round_positive(amount: Fraction) -> int:
    return int(amount + Fraction(1, 2))
