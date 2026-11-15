from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from backend.app.core.security import COMPANY_ADMIN, Identity
from backend.app.models import UserRole
from backend.app.models.invoices import Invoice, InvoiceLine, InvoiceValidation, PurchaseOrder
from backend.app.models.payments import (
    DepartmentApprovalScope, PaymentApproval, PaymentAttempt, PaymentReconciliation, PaymentRequest, PaymentSchedule,
)
from backend.app.models.vendors import Vendor, VendorBankAccount, VendorEvidence
from backend.app.policies.invoices import match_invoice
from backend.app.policies.payments import amount_requirement
from backend.app.schemas.payments import ApprovalRead, ExecutorOutcome, PaymentDecision, PaymentRead, PaymentRequirements, PaymentReview
from backend.app.schemas.policies import ApprovalRole, MAX_MINOR, PaymentPolicy
from backend.app.services.gateway import ExecutionContext, Gateway, Operation, Permission
from backend.app.services.invoices import invoice_read, require_record, scoped
from backend.app.services.payment_executor import observe_operation, simulate_payment
from backend.app.services.policies import active_version, policy_configuration
from backend.app.services.vendors import current_vendor_evidence

COMPANY_TIMEZONE = ZoneInfo("Asia/Kolkata")
REVIEW_ROLES = frozenset({"DEPARTMENT_MANAGER", "FINANCE_MANAGER", "CFO"})
TENANT_READ_ROLES = frozenset({COMPANY_ADMIN, "AUDITOR", "FINANCE_MANAGER", "CFO"})
PAYMENT_AGENT = Permission(agent_kind="payment")
REVIEWER = Permission(human_roles=REVIEW_ROLES)
RECONCILER = Permission(human_roles=frozenset({COMPANY_ADMIN, "FINANCE_MANAGER", "CFO"}))
CONTROL_NAMES = frozenset({
    "invoice_verified", "purchase_order_matched", "receipt_verified", "vendor_verified",
    "no_duplicate_payment", "bank_verified", "currency_valid", "amount_valid", "due_date_valid",
})
APPROVAL_FIELDS = ("policy_version_id", "account_ref_id", "bank_account_version", "amount_minor", "currency")
OPEN = {"HOLD", "PENDING_APPROVAL", "APPROVED", "SCHEDULED"}
TRANSITIONS = {
    "PROPOSED": {"PENDING_CHECKS"},
    "PENDING_CHECKS": {"HOLD", "PENDING_APPROVAL", "APPROVED"},
    "HOLD": {"PENDING_APPROVAL", "APPROVED", "CANCELLED"},
    "PENDING_APPROVAL": {"HOLD", "APPROVED", "REJECTED", "CANCELLED"},
    "APPROVED": {"HOLD", "PENDING_APPROVAL", "SCHEDULED", "CANCELLED"},
    "SCHEDULED": {"HOLD", "PENDING_APPROVAL", "APPROVED", "EXECUTING", "CANCELLED"},
    "EXECUTING": {"HOLD", "PENDING_APPROVAL", "APPROVED", "PAID", "FAILED", "RECONCILIATION_REQUIRED"},
    "RECONCILIATION_REQUIRED": {"PAID", "FAILED"},
    "PAID": set(), "FAILED": set(), "REJECTED": set(), "CANCELLED": set(),
}


def payment_rows(model, payment: PaymentRequest):
    return scoped(model, payment.tenant_id).where(model.payment_id == payment.payment_id)


def department_categories(tenant: str, reviewer_id: str):
    return scoped(DepartmentApprovalScope, tenant).where(DepartmentApprovalScope.reviewer_id == reviewer_id
        ).with_only_columns(DepartmentApprovalScope.purchase_category)


def visible_payments(caller: Identity, tenant: str):
    caller.require_tenant(tenant)
    query = scoped(PaymentRequest, tenant)
    if PAYMENT_AGENT.allows(caller):
        return query.where(PaymentRequest.created_by_agent_id == caller.id)
    if caller.kind == "human" and caller.roles & TENANT_READ_ROLES:
        return query
    if caller.kind == "human" and "DEPARTMENT_MANAGER" in caller.roles:
        categories = department_categories(tenant, caller.id)
        current_category = select(PurchaseOrder.category).join(Invoice, (Invoice.tenant_id == PurchaseOrder.tenant_id)
            & (Invoice.po_id == PurchaseOrder.po_id)).where(Invoice.tenant_id == tenant,
                Invoice.invoice_id == PaymentRequest.invoice_id).scalar_subquery()
        return query.where(PaymentRequest.purchase_category.in_(categories), current_category.in_(categories))
    raise HTTPException(403, "Payment access denied")


def read_payment(db: Session, caller: Identity, tenant: str, payment_id: UUID) -> PaymentRequest:
    row = db.scalar(visible_payments(caller, tenant).where(PaymentRequest.payment_id == payment_id))
    if row is None:
        raise HTTPException(404, "Payment not found")
    return row


def approval_roles(db: Session, tenant: str, reviewer_id: str, category: str,
                   bank_evidence: VendorEvidence | None) -> set[str]:
    if bank_evidence is None or bank_evidence.verified_by == reviewer_id:
        return set()
    roles = set(db.scalars(scoped(UserRole, tenant).where(UserRole.user_id == reviewer_id)
                           .with_only_columns(UserRole.role_name))) & REVIEW_ROLES
    if "DEPARTMENT_MANAGER" in roles and db.get(DepartmentApprovalScope, (tenant, reviewer_id, category)) is None:
        roles.remove("DEPARTMENT_MANAGER")
    return roles


@dataclass
class ControlCheck:
    invoice: Invoice
    vendor: Vendor | None
    bank_evidence: VendorEvidence | None
    purchase_order: PurchaseOrder | None
    validation: InvoiceValidation | None
    failures: list[str]
    binding: dict
    roles: list[ApprovalRole]


def check_controls(db: Session, invoice: Invoice, context: ExecutionContext,
                   payment: PaymentRequest | None) -> ControlCheck:
    tenant = invoice.tenant_id
    policy = context.configuration
    failures = []
    if not isinstance(policy, PaymentPolicy):
        failures.append("PAYMENT_POLICY_UNAVAILABLE")
    elif set(policy.mandatory_controls) - CONTROL_NAMES:
        failures.append("UNKNOWN_PAYMENT_CONTROL")

    validation = db.scalar(scoped(InvoiceValidation, tenant).where(
        InvoiceValidation.invoice_id == invoice.invoice_id,
        InvoiceValidation.validation_version == invoice.validation_version,
    ))
    po = db.get(PurchaseOrder, (tenant, invoice.po_id)) if invoice.po_id is not None else None
    vendor = db.get(Vendor, (tenant, invoice.vendor_id)) if invoice.vendor_id is not None else None
    if vendor is None or vendor.status != "ACTIVE":
        failures.append("VENDOR_NOT_ACTIVE")
    bank = current_vendor_evidence(db, vendor).get("BANK") if vendor is not None else None
    account = None
    if bank is not None and bank.verification_status == "VERIFIED":
        account = db.scalar(scoped(VendorBankAccount, tenant).where(
            VendorBankAccount.vendor_id == vendor.vendor_id, VendorBankAccount.evidence_id == bank.evidence_id,
            VendorBankAccount.verification_version == bank.verification_version,
            VendorBankAccount.verification_status == "VERIFIED",
        ))

    invoice_version = active_version(db, tenant, "invoice")
    try:
        invoice_policy = policy_configuration(invoice_version) if invoice_version is not None else None
    except HTTPException:
        invoice_policy = None
    if (account is None or invoice_policy is None
            or not timedelta(0) <= context.now - bank.verified_at <= timedelta(days=invoice_policy.vendor_verification_max_age_days)
            or not timedelta(0) <= context.now - account.verified_at <= timedelta(days=invoice_policy.vendor_verification_max_age_days)):
        failures.append("CURRENT_BANK_ACCOUNT_UNVERIFIED")

    if invoice.status != "VALIDATED" or not invoice_read(db, invoice).validation_current:
        failures.append("INVOICE_VALIDATION_STALE")
    if po is None or po.status != "AUTHORIZED" or po.vendor_id != invoice.vendor_id:
        failures.append("PURCHASE_ORDER_UNVERIFIED")
    amount = invoice.total_amount_minor
    valid_amount = amount is not None and 0 < amount <= MAX_MINOR
    if not valid_amount:
        failures.append("INVALID_PAYMENT_AMOUNT")
    if not isinstance(policy, PaymentPolicy) or invoice.currency != policy.currency:
        failures.append("INVALID_PAYMENT_CURRENCY")
    if (invoice.invoice_date is None or invoice.due_date is None or invoice.due_date < invoice.invoice_date
            or invoice.invoice_date > context.now.astimezone(COMPANY_TIMEZONE).date()):
        failures.append("INVALID_PAYMENT_DUE_DATE")

    if invoice.status == "VALIDATED" and validation is not None and invoice_policy is not None:
        # Use the validation date for invoice-age intake rules. Long PO terms can exceed the intake age limit.
        validated_fields = (validation.snapshot.get("invoice_extraction") or {}).get("fields") or {}
        match_fields = {
            "total_amount_minor": amount, "currency": invoice.currency, "subtotal_minor": invoice.subtotal_minor,
            "tax_minor": invoice.tax_minor, "invoice_date": str(invoice.invoice_date), "due_date": str(invoice.due_date),
        }
        if any(validated_fields.get(name) != value for name, value in match_fields.items()):
            failures.append("INVOICE_FINANCIAL_DETAILS_CHANGED")
        if not failures:
            lines = list(db.scalars(scoped(InvoiceLine, tenant).where(InvoiceLine.invoice_id == invoice.invoice_id)))
            match_failures, receipts, mode = match_invoice(
                db, invoice, lines, po, invoice_policy, validation.validated_at, link_lines=False,
            )
            failures.extend(match_failures)
            if mode != "THREE_WAY" or not receipts:
                failures.append("THREE_WAY_RECEIPT_REQUIRED")

    duplicate = scoped(PaymentRequest, tenant).where(or_(
        PaymentRequest.invoice_id == invoice.invoice_id,
        (PaymentRequest.vendor_id == invoice.vendor_id)
        & (PaymentRequest.normalized_invoice_number == invoice.normalized_number),
        PaymentRequest.document_fingerprint == invoice.document_fingerprint,
    ))
    if payment is not None:
        duplicate = duplicate.where(PaymentRequest.payment_id != payment.payment_id)
    if db.scalar(duplicate.with_only_columns(PaymentRequest.payment_id).limit(1)) is not None:
        failures.append("DUPLICATE_PAYMENT")

    binding = {}
    if not failures:
        binding = {
            "policy_version_id": context.version.id,
            "account_ref_id": account.account_ref_id, "bank_account_version": account.bank_account_version,
            "vendor_id": invoice.vendor_id, "currency": invoice.currency, "amount_minor": amount,
            "due_date": invoice.due_date, "invoice_validation_version": invoice.validation_version,
            "normalized_invoice_number": invoice.normalized_number, "document_fingerprint": invoice.document_fingerprint,
            "purchase_category": po.category,
        }
    roles = amount_requirement(policy, amount)[0] if isinstance(policy, PaymentPolicy) and valid_amount else []
    return ControlCheck(invoice, vendor, bank, po, validation, list(dict.fromkeys(failures)), binding, roles)


def binding_matches(payment: PaymentRequest, check: ControlCheck) -> bool:
    return bool(check.binding) and all(getattr(payment, name) == value for name, value in check.binding.items())


def recorded_approvals(db: Session, payment: PaymentRequest) -> list[PaymentApproval]:
    return list(db.scalars(payment_rows(PaymentApproval, payment)
                           .order_by(PaymentApproval.decided_at, PaymentApproval.approval_id)))


def valid_approval(db: Session, payment: PaymentRequest, check: ControlCheck, approval: PaymentApproval) -> bool:
    return (approval.decision == "APPROVE" and approval.payment_version == payment.payment_version
            and approval.reviewer_role in check.roles
            and all(getattr(approval, name) == getattr(payment, name) for name in APPROVAL_FIELDS)
            and approval.reviewer_role in approval_roles(
                db, payment.tenant_id, approval.reviewer_id, payment.purchase_category, check.bank_evidence,
            ))


def current_requirements(db: Session, payment: PaymentRequest, caller: Identity) -> PaymentRequirements:
    version = active_version(db, payment.tenant_id, "payment")
    try:
        policy = policy_configuration(version) if version is not None else None
    except HTTPException:
        policy = None
    now = db.scalar(select(func.clock_timestamp()))
    invoice = db.get(Invoice, (payment.tenant_id, payment.invoice_id))
    check = check_controls(db, invoice, ExecutionContext(version, policy, now), payment)
    matches = binding_matches(payment, check)
    approvals = [
        ApprovalRead.model_validate(row).model_copy(update={"valid": matches and valid_approval(db, payment, check, row)})
        for row in recorded_approvals(db, payment)
    ]
    filled = {row.reviewer_role for row in approvals if row.valid}
    missing = [role for role in check.roles if role not in filled]
    eligible = set()
    if (matches and payment.status == "PENDING_APPROVAL" and REVIEWER.allows(caller)
            and not any(row.payment_version == payment.payment_version and row.reviewer_id == caller.id for row in approvals)):
        eligible = approval_roles(db, payment.tenant_id, caller.id, payment.purchase_category, check.bank_evidence)
    snapshot = check.validation.snapshot if check.validation else {}
    return PaymentRequirements(
        payment=PaymentRead.model_validate(payment), active_policy_version_id=version.id if version else None,
        mandatory_controls=policy.mandatory_controls if policy else [], binding_current=matches,
        required_roles=check.roles, missing_roles=missing, caller_approval_roles=[role for role in missing if role in eligible],
        approvals=approvals, failure_codes=check.failures, vendor_status=check.vendor.status if check.vendor else None,
        invoice_status=invoice.status, invoice_validation_id=check.validation.validation_id if check.validation else None,
        purchase_order_id=invoice.po_id, bank_evidence_id=check.bank_evidence.evidence_id if check.bank_evidence else None,
        vendor_evidence_ids=snapshot.get("vendor_evidence_ids", []),
        evidence_refs=check.validation.evidence_refs if check.validation else [],
    )


class PaymentWorkflow:
    def __init__(self, db: Session, caller: Identity, context: ExecutionContext, trace: str):
        self.db = db
        self.caller = caller
        self.context = context
        self.trace = trace
        self.payment: PaymentRequest | None = None
        self.previous_status = None
        self.transitions = []
        self.changed = False
        self.check: ControlCheck | None = None
        self.missing_roles = []

    @property
    def now(self) -> datetime:
        return self.context.now

    def load(self, payment_id: UUID) -> None:
        payment = require_record(self.db, PaymentRequest, self.caller.tenant_id, payment_id, "Payment")
        if self.caller.kind == "agent" and payment.created_by_agent_id != self.caller.id:
            raise HTTPException(403, "Payment is assigned to another agent")
        self.payment = payment
        self.previous_status = payment.status

    def transition(self, target: str) -> None:
        payment = self.payment
        if target == payment.status:
            return
        if target not in TRANSITIONS[payment.status]:
            raise HTTPException(409, f"Payment cannot transition from {payment.status} to {target}")
        payment.status = target
        payment.updated_at = self.now
        self.transitions.append(target)
        self.changed = True

    def result(self, reason: str, *, decision=None, **details) -> PaymentDecision:
        row = self.payment
        if decision is None:
            decision = {"HOLD": "HOLD", "PENDING_APPROVAL": "REQUIRES_REVIEW", "REJECTED": "REJECT",
                        "RECONCILIATION_REQUIRED": "HOLD", "FAILED": "HOLD"}.get(row.status, "ALLOW")
        return PaymentDecision(
            decision=decision, executed=self.changed, reason=reason, trace_id=self.trace,
            payment_id=row.payment_id, invoice_id=row.invoice_id, vendor_id=row.vendor_id,
            status=row.status, previous_status=self.previous_status, transitions=self.transitions,
            payment_version=row.payment_version, bound_policy_version_id=row.policy_version_id,
            account_ref_id=row.account_ref_id, bank_account_version=row.bank_account_version,
            amount_minor=row.amount_minor, currency=row.currency, due_date=row.due_date,
            required_roles=self.check.roles if self.check else [], missing_roles=self.missing_roles,
            failure_codes=self.check.failures if self.check else [],
            evidence_ids=[self.check.bank_evidence.evidence_id] if self.check and self.check.bank_evidence else [],
            **details,
        )

    def propose(self, invoice_id: UUID, key: str) -> PaymentDecision:
        invoice = require_record(self.db, Invoice, self.caller.tenant_id, invoice_id, "Invoice")
        check = check_controls(self.db, invoice, self.context, None)
        if check.failures:
            raise HTTPException(409, ", ".join(check.failures))
        self.payment = PaymentRequest(
            tenant_id=invoice.tenant_id, invoice_id=invoice_id, status="PROPOSED", payment_version=1,
            created_by_agent_id=self.caller.id, idempotency_key=key,
            created_at=self.now, updated_at=self.now, **check.binding,
        )
        self.db.add(self.payment)
        self.db.flush()
        self.transitions.append("PROPOSED")
        self.transition("PENDING_CHECKS")
        self.check = check
        self.missing_roles = check.roles
        self.transition("PENDING_APPROVAL" if check.roles else "APPROVED")
        return self.result("Payment checks completed")

    def schedule_row(self) -> PaymentSchedule | None:
        return self.db.scalar(payment_rows(PaymentSchedule, self.payment))

    def close_schedule(self, status: str) -> None:
        job = self.schedule_row()
        if job is not None and job.status != status:
            job.status = status
            job.last_checked_at = self.now
            job.next_check_at = None
            self.changed = True

    def refresh(self) -> None:
        payment = self.payment
        invoice = self.db.get(Invoice, (payment.tenant_id, payment.invoice_id))
        self.check = check = check_controls(self.db, invoice, self.context, payment)
        if check.failures:
            if payment.status != "HOLD":
                payment.payment_version += 1
            self.missing_roles = check.roles
            self.transition("HOLD")
            self.close_schedule("BLOCKED")
            return
        changed = not binding_matches(payment, check)
        if changed:
            for name, value in check.binding.items():
                setattr(payment, name, value)
            payment.payment_version += 1
            payment.updated_at = self.now
            self.changed = True
        self.update_missing_roles()
        if self.missing_roles:
            self.transition("PENDING_APPROVAL")
            self.close_schedule("BLOCKED")
        elif changed or payment.status not in {"SCHEDULED", "EXECUTING"}:
            self.transition("APPROVED")
            self.close_schedule("BLOCKED")

    def update_missing_roles(self) -> None:
        filled = {
            row.reviewer_role for row in recorded_approvals(self.db, self.payment)
            if valid_approval(self.db, self.payment, self.check, row)
        }
        self.missing_roles = [role for role in self.check.roles if role not in filled]

    def review(self, body: PaymentReview) -> PaymentDecision:
        payment = self.payment
        invoice = self.db.get(Invoice, (payment.tenant_id, payment.invoice_id))
        current_po = self.db.get(PurchaseOrder, (payment.tenant_id, invoice.po_id)) if invoice.po_id else None
        account = self.db.get(VendorBankAccount, (payment.tenant_id, payment.account_ref_id))
        bank = self.db.get(VendorEvidence, (payment.tenant_id, account.evidence_id))
        category = current_po.category if current_po is not None else payment.purchase_category
        roles = approval_roles(self.db, payment.tenant_id, self.caller.id, category, bank)
        required_roles, _ = amount_requirement(self.context.configuration, payment.amount_minor)
        if roles.isdisjoint(required_roles):
            raise HTTPException(403, "Independent reviewer with a required role and scope is needed")
        if body.payment_version != payment.payment_version:
            raise HTTPException(409, "Payment version changed. Review current requirements")
        if payment.status != "PENDING_APPROVAL":
            raise HTTPException(409, "Payment is not pending approval")
        self.refresh()
        if payment.payment_version != body.payment_version or payment.status != "PENDING_APPROVAL":
            return self.result("Payment changed. Review the current evidence before deciding", decision="HOLD")
        roles = approval_roles(self.db, payment.tenant_id, self.caller.id, payment.purchase_category, self.check.bank_evidence)
        if any(row.reviewer_id == self.caller.id and row.payment_version == payment.payment_version
               for row in recorded_approvals(self.db, payment)):
            raise HTTPException(409, "Reviewer has already decided on this payment version")
        eligible = [role for role in self.missing_roles
                    if role in roles and (body.approval_for is None or body.approval_for == role)]
        if not eligible:
            raise HTTPException(403, "Reviewer cannot fill a remaining approval requirement")
        approval = PaymentApproval(
            tenant_id=payment.tenant_id, payment_id=payment.payment_id, reviewer_id=self.caller.id,
            reviewer_role=eligible[0], payment_version=payment.payment_version, decided_at=self.now,
            reason=body.reason, decision=body.decision, **{name: getattr(payment, name) for name in APPROVAL_FIELDS},
        )
        self.db.add(approval)
        self.db.flush()
        self.changed = True
        payment.updated_at = self.now
        if body.decision == "REJECT":
            self.transition("REJECTED")
            self.close_schedule("CLOSED")
        else:
            self.update_missing_roles()
            if not self.missing_roles:
                self.transition("APPROVED")
        return self.result("Reviewer decision recorded", approval_id=approval.approval_id,
                           reviewer_role=approval.reviewer_role, approval_decision=approval.decision)

    def schedule(self) -> PaymentDecision:
        if self.payment.status not in OPEN:
            raise HTTPException(409, "Payment cannot be scheduled in its current state")
        self.refresh()
        if self.payment.status != "APPROVED":
            return self.result("Payment already scheduled" if self.payment.status == "SCHEDULED"
                               else "Payment is awaiting checks or approvals")
        scheduled_for = self.due_at()
        job = self.schedule_row()
        if job is None:
            job = PaymentSchedule(tenant_id=self.payment.tenant_id, payment_id=self.payment.payment_id)
            self.db.add(job)
        job.status = "SCHEDULED"
        job.scheduled_for = job.next_check_at = scheduled_for
        job.last_checked_at = self.now
        self.transition("SCHEDULED")
        return self.result("Payment scheduled")

    def due_at(self) -> datetime:
        return datetime.combine(self.payment.due_date, time.min, COMPANY_TIMEZONE).astimezone(UTC)

    def cancel(self) -> PaymentDecision:
        self.transition("CANCELLED")
        self.close_schedule("CLOSED")
        return self.result("Payment cancelled")

    def claim(self) -> PaymentDecision:
        if self.payment.status != "SCHEDULED":
            return self.result("Payment does not need a new claim")
        job = self.schedule_row()
        if job is None or job.status != "SCHEDULED" or self.now < max(job.scheduled_for, self.due_at()):
            return self.result("Payment is not due", decision="HOLD")
        self.refresh()
        if self.payment.status != "SCHEDULED":
            return self.result("Payment requires renewed checks, approvals or scheduling", decision="HOLD")
        attempt = self.db.scalar(payment_rows(PaymentAttempt, self.payment))
        if attempt is None:
            # One business operation per invoice payment, including claim recovery.
            attempt = PaymentAttempt(tenant_id=self.payment.tenant_id, payment_id=self.payment.payment_id,
                                     operation_key=self.payment.payment_id, attempt_number=1)
            self.db.add(attempt)
        elif attempt.status != "BLOCKED":
            raise HTTPException(409, "Payment already has an execution attempt")
        attempt.status = "CLAIMED"
        attempt.claimed_at = self.now
        attempt.completed_at = attempt.failure_reason = None
        job.status = "CLAIMED"
        job.last_checked_at = job.next_check_at = self.now
        self.transition("EXECUTING")
        self.db.flush()
        return self.result("Payment claim committed for simulation", attempt_id=attempt.attempt_id,
                           operation_key=attempt.operation_key)

    def execute_claim(self, outcome: ExecutorOutcome, unknown_confirmation: ExecutorOutcome) -> PaymentDecision:
        if self.payment.status != "EXECUTING":
            return self.result("Payment does not have an active claim")
        attempt = self.db.scalar(payment_rows(PaymentAttempt, self.payment))
        job = self.schedule_row()
        if (attempt is None or attempt.status != "CLAIMED" or job is None or job.status != "CLAIMED"
                or self.now < max(job.scheduled_for, self.due_at())):
            raise HTTPException(409, "No valid execution claim is available")
        self.refresh()
        if self.payment.status != "EXECUTING":
            attempt.status = "BLOCKED"
            attempt.completed_at = self.now
            attempt.failure_reason = "Controls changed after claim"
            return self.result(attempt.failure_reason, decision="HOLD", attempt_id=attempt.attempt_id,
                               operation_key=attempt.operation_key)

        operation = simulate_payment(self.db, attempt, outcome, self.now, unknown_confirmation)
        attempt.executor_reference = operation.executor_reference
        self.finish_attempt(attempt, operation.outcome)
        recon = None
        if operation.outcome == "UNKNOWN":
            recon = PaymentReconciliation(
                tenant_id=attempt.tenant_id, payment_id=attempt.payment_id, attempt_id=attempt.attempt_id,
                reconciliation_status="OPEN", observed_executor_status="UNKNOWN", created_at=self.now,
            )
            self.db.add(recon)
        self.close_schedule("CLOSED")
        self.db.flush()
        return self.result("Simulator outcome recorded", attempt_id=attempt.attempt_id, operation_key=attempt.operation_key,
                           observed_executor_status=operation.outcome, reconciliation_id=recon.reconciliation_id if recon else None)

    def finish_attempt(self, attempt: PaymentAttempt, outcome: ExecutorOutcome) -> None:
        attempt.status = outcome
        attempt.completed_at = attempt.completed_at or self.now
        attempt.failure_reason = {"DEFINITIVE_FAILURE": "Simulator confirmed failure",
                                  "UNKNOWN": "Simulator confirmation timed out"}.get(outcome)
        self.transition({"SUCCESS": "PAID", "DEFINITIVE_FAILURE": "FAILED",
                         "UNKNOWN": "RECONCILIATION_REQUIRED"}[outcome])

    def reconcile(self, reason: str) -> PaymentDecision:
        case = self.db.scalar(payment_rows(PaymentReconciliation, self.payment))
        if case is None:
            raise HTTPException(409, "Payment has no reconciliation case")
        attempt = self.db.get(PaymentAttempt, (self.payment.tenant_id, case.attempt_id))
        if self.payment.status == "RECONCILIATION_REQUIRED":
            observed = observe_operation(self.db, attempt, self.now)
            case.observed_executor_status = observed
            case.resolution_reason = reason
            self.changed = True
            if observed != "UNKNOWN":
                self.finish_attempt(attempt, observed)
                case.reconciliation_status = "RESOLVED"
                case.resolved_by = self.caller.id
                case.resolved_at = self.now
        return self.result("Simulator observation recorded", attempt_id=attempt.attempt_id, operation_key=attempt.operation_key,
                           observed_executor_status=case.observed_executor_status, reconciliation_id=case.reconciliation_id)


def run_payment_action(
    gateway: Gateway, operation: Operation, handler, *, payment_id: UUID | None = None,
    idempotency_key: str | None = None, payload=None, audit_note: str | None = None,
    success_status: int = 200, invoice_id: UUID | None = None,
):
    def evaluate(context: ExecutionContext) -> PaymentDecision:
        workflow = PaymentWorkflow(gateway.db, gateway.caller, context, gateway.trace_id)
        if payment_id is not None:
            workflow.load(payment_id)
        return handler(workflow)

    def subject_agent() -> str | None:
        payment = gateway.db.get(PaymentRequest, (gateway.tenant_id, payment_id)) if payment_id is not None else None
        return payment.created_by_agent_id if payment is not None else None

    return gateway.execute(
        operation, PaymentDecision, evaluate, idempotency_key=idempotency_key, payload=payload,
        subject_agent=subject_agent, success_status=success_status, audit_note=audit_note,
        audit_subject={"payment_id": payment_id, "invoice_id": invoice_id},
    )
