from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints, field_validator,
)

from backend.app.schemas.gateway import GatewayDecision


Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Reference = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")]
Category = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,39}$")]
Currency = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]
Money = Annotated[int, Field(strict=True, ge=0, le=999_999_999_999_999_999)]
LineNumber = Annotated[int, Field(strict=True, ge=1, le=2_147_483_647)]
TermDays = Annotated[int, Field(strict=True, ge=0, le=365)]
Status = Literal["RECEIVED", "EXTRACTED", "PENDING_VALIDATION", "VALIDATED", "HOLD", "DISPUTED", "REJECTED"]
DuplicateClassification = Literal["CONFIRMED_DUPLICATE", "POSSIBLE_DUPLICATE", "NO_DUPLICATE_FOUND"]


def reject_inexact_quantity(value):
    if not isinstance(value, (str, int, Decimal)) or isinstance(value, bool):
        raise ValueError("Use a decimal string or integer for quantities")
    return value


Measure = Annotated[Decimal, BeforeValidator(reject_inexact_quantity),
                    Field(ge=0, max_digits=15, decimal_places=4)]
Quantity = Annotated[Measure, Field(gt=0)]


class InvoiceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class InvoicePolicy(InvoiceRequest):
    allowed_currencies: Annotated[list[Currency], Field(min_length=1, max_length=32)]
    require_bank_verification: Annotated[bool, Field(strict=True)]
    vendor_verification_max_age_days: Annotated[int, Field(strict=True, ge=1, le=3650)]
    max_invoice_age_days: Annotated[int, Field(strict=True, ge=0, le=3650)]
    two_way_categories: Annotated[list[Category], Field(max_length=32)]
    rounding_tolerance_minor: Money
    unit_price_variance_minor: Money
    receipt_overdelivery_quantity: Measure
    tax_variance_minor: Money
    due_date_variance_days: TermDays
    possible_duplicate_date_window_days: TermDays = 0
    require_reviewer: Annotated[bool, Field(strict=True)]


class PurchaseOrderLineInput(InvoiceRequest):
    line_number: LineNumber
    item_description: Text
    quantity_ordered: Quantity
    unit_price_minor: Money
    tax_amount_minor: Money
    line_total_minor: Money


class PurchaseOrderInput(InvoiceRequest):
    vendor_id: UUID
    po_number: Text
    currency: Currency
    authorized_amount_minor: Annotated[Money, Field(gt=0)]
    category: Category
    payment_terms_days: TermDays
    issued_at: AwareDatetime
    expected_delivery_date: date | None = None
    lines: Annotated[list[PurchaseOrderLineInput], Field(min_length=1, max_length=100)]


class ReceiptLineInput(InvoiceRequest):
    po_line_id: UUID
    quantity_received: Quantity
    quantity_accepted: Measure


class ReceiptInput(InvoiceRequest):
    po_id: UUID
    receipt_number: Text
    received_at: AwareDatetime
    evidence_ref: Reference
    lines: Annotated[list[ReceiptLineInput], Field(min_length=1, max_length=100)]


class InvoiceLineInput(InvoiceRequest):
    po_line_number: LineNumber
    description: Text
    quantity: Quantity
    unit_price_minor: Money
    tax_minor: Money
    line_total_minor: Money


class InvoiceInput(InvoiceRequest):
    vendor_id: UUID | None = None
    supplier_name: Text
    gstin: Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True,
                                            pattern=r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][0-9A-Z]Z[0-9A-Z]$")] | None = None
    invoice_number: Text
    po_number: Text
    invoice_date: date
    due_date: date
    currency: Currency
    subtotal_minor: Money
    tax_minor: Money
    total_amount_minor: Annotated[Money, Field(gt=0)]
    source_document_ref: Reference | None = None
    lines: Annotated[list[InvoiceLineInput], Field(min_length=1, max_length=100)]

    @field_validator("invoice_date", "due_date", mode="before")
    @classmethod
    def require_calendar_date(cls, value):
        if type(value) is date:
            return value
        if isinstance(value, str) and len(value) == 10:
            return date.fromisoformat(value)
        raise ValueError("Use a YYYY-MM-DD calendar date")


class ExtractionResult(BaseModel):
    status: Literal["EXTRACTED", "REVIEW_REQUIRED"]
    fields: InvoiceInput | None = None
    issue: str | None = None
    confidence: Literal["HIGH", "UNDETERMINED"] | None = None
    field_pages: dict[str, list[int]] = Field(default_factory=dict)


class ReviewInput(InvoiceRequest):
    decision: Literal["REQUEST_CORRECTION", "DISPUTE", "REJECT", "AUTHORIZE_RETRY"]
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class DuplicateCandidate(BaseModel):
    invoice_id: UUID
    classification: DuplicateClassification
    signals: list[str]


class InvoiceDecision(GatewayDecision):
    invoice_id: UUID | None = None
    invoice_status: Status | None = None
    transitions: list[Status] = Field(default_factory=list)
    validation_id: UUID | None = None
    validation_version: int | None = None
    vendor_verification_version: int | None = None
    case_id: UUID | None = None
    failure_codes: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    duplicate_classification: DuplicateClassification | None = None
    po_id: UUID | None = None
    receipt_id: UUID | None = None


class PurchaseOrderLineRead(PurchaseOrderLineInput):
    model_config = ConfigDict(from_attributes=True)
    po_line_id: UUID


class PurchaseOrderRead(PurchaseOrderInput):
    model_config = ConfigDict(from_attributes=True)
    po_id: UUID
    status: str
    lines: list[PurchaseOrderLineRead]
    created_at: datetime
    updated_at: datetime


class ReceiptLineRead(ReceiptLineInput):
    model_config = ConfigDict(from_attributes=True)
    receipt_line_id: UUID


class ReceiptRead(ReceiptInput):
    model_config = ConfigDict(from_attributes=True)
    receipt_id: UUID
    status: str
    verified_by: str | None
    verified_at: datetime | None
    lines: list[ReceiptLineRead]


class InvoiceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    invoice_id: UUID
    tenant_id: str
    vendor_id: UUID | None
    po_id: UUID | None
    invoice_number: str | None
    invoice_date: date | None
    due_date: date | None
    currency: str | None
    subtotal_minor: int | None
    tax_minor: int | None
    total_amount_minor: int | None
    status: Status
    source_document_ref: str | None
    extraction_status: str
    validation_version: int
    revision: int
    validation_current: bool = False
    extraction: ExtractionResult
    created_at: datetime
    updated_at: datetime


class ValidationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    validation_id: UUID
    invoice_id: UUID
    policy_version_id: UUID
    vendor_verification_version: int | None
    result: Status
    failure_codes: list[str]
    evidence_refs: list[str]
    duplicate_classification: DuplicateClassification
    duplicate_candidates: list[DuplicateCandidate]
    trace_id: str
    validated_at: datetime
    validation_version: int
    revision: int
    snapshot: dict


class InvoiceReviewRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    case_id: UUID
    invoice_id: UUID
    reason: str
    status: str
    assigned_reviewer: str | None
    resolution: str | None
    disputed: bool
    created_at: datetime
    resolved_at: datetime | None


class InvoiceReviewDetail(InvoiceReviewRead):
    invoice: InvoiceRead
    validation: ValidationRead | None
    purchase_order: PurchaseOrderRead | None
    receipts: list[ReceiptRead]


class ValidatedInvoiceRead(BaseModel):
    invoice: InvoiceRead
    validation: ValidationRead
