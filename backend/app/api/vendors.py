from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from sqlalchemy.orm import Session

from backend.app.core.database import Database
from backend.app.core.security import COMPANY_ADMIN, REVIEWER_ROLE, VERIFIER_ROLE, Caller, Identity
from backend.app.models.vendors import Vendor, VendorEvidence, VendorReviewCase
from backend.app.schemas.policies import Identifier
from backend.app.schemas.vendors import (
    EvidenceRead, EvidenceSubmission, EvidenceVerification, ReasonRequest, ReviewDecision,
    ReviewDetail, ReviewRead, ReviewStatus, VendorDecision, VendorProposal, VendorRead, VendorStatus,
)
from backend.app.services.gateway import ExecutionContext, Gateway, Operation, Permission
from backend.app.services.vendors import (
    VendorWorkflow, evidence_for, get_case, get_vendor, review_cases_for, vendors_for,
)


router = APIRouter(tags=["vendors"])
IdempotencyKey = Annotated[str, Header(
    alias="Idempotency-Key", pattern=r"^[A-Za-z0-9_-]{1,128}$",
    description="Retry an identical request with the same key. Use a new key for a new attempt.",
)]
Limit = Annotated[int, Query(ge=1, le=200)]
Offset = Annotated[int, Query(ge=0)]
VENDOR_AGENT = Permission(agent_kind="vendor")
VERIFIER = Permission(human_role=VERIFIER_ROLE)
REVIEWER = Permission(human_role=REVIEWER_ROLE)
ADMIN = Permission(human_role=COMPANY_ADMIN)
WRITE_ERRORS = dict.fromkeys(
    (403, 404, 409, 503), {"model": VendorDecision, "description": "Gateway decision for a blocked request"},
)


class VendorGateway:
    def __init__(self, tenant_id: Identifier, caller: Caller, db: Database, request: Request, response: Response):
        self.gateway = Gateway(db, caller, tenant_id, request.state.trace_id)
        self.workflow = VendorWorkflow(db, caller, request.state.trace_id)
        self.response = response

    def run(
        self, action: str, permission: Permission, handler: Callable[[VendorWorkflow], VendorDecision],
        *, vendor_id: UUID | None = None, case_id: UUID | None = None,
        idempotency_key: str | None = None, payload: object = None, success_status: int = 200,
        audit_note: str | None = None,
    ) -> VendorDecision:
        def evaluate(context: ExecutionContext) -> VendorDecision:
            self.workflow.start(context)
            if vendor_id is not None:
                self.workflow.for_vendor(vendor_id)
            return handler(self.workflow)

        def subject_agent() -> str | None:
            if self.workflow.vendor is not None:
                return self.workflow.vendor.submitted_by
            if case_id is not None:
                case = self.gateway.db.get(VendorReviewCase, (self.gateway.tenant_id, case_id))
                if case is not None:
                    return self.gateway.db.get(Vendor, (case.tenant_id, case.vendor_id)).submitted_by
            if vendor_id is not None:
                vendor = self.gateway.db.get(Vendor, (self.gateway.tenant_id, vendor_id))
                if vendor is not None:
                    return vendor.submitted_by
            return None

        status, result = self.gateway.execute(
            Operation("vendor", action, permission), VendorDecision, evaluate,
            idempotency_key=idempotency_key, payload=payload, subject_agent=subject_agent,
            success_status=success_status, audit_note=audit_note,
        )
        self.response.status_code = status
        return result

    def review(self, case_id: UUID, decision: ReviewDecision) -> VendorDecision:
        def resolve(workflow: VendorWorkflow) -> VendorDecision:
            case = get_case(workflow.db, workflow.caller.tenant_id, case_id)
            workflow.for_vendor(case.vendor_id)
            result = workflow.decide(case, decision)
            result.case_id = case_id
            return result

        return self.run("VENDOR_REVIEW_DECISION", REVIEWER, resolve, case_id=case_id, audit_note=decision.reason)


VendorWrite = Annotated[VendorGateway, Depends()]


def require_reviewer(caller: Identity, tenant_id: str) -> None:
    caller.require_tenant(tenant_id)
    if not REVIEWER.allows(caller):
        raise HTTPException(403, "Vendor reviewer required")


def read_evidence(db: Session, vendor: Vendor) -> list[EvidenceRead]:
    rows = db.scalars(evidence_for(vendor).order_by(VendorEvidence.submitted_at, VendorEvidence.evidence_id))
    return [EvidenceRead.model_validate(row) for row in rows]


@router.post("/vendors", status_code=201, responses=WRITE_ERRORS, summary="Propose and screen a new vendor")
def create_vendor(proposal: VendorProposal, key: IdempotencyKey, gateway: VendorWrite) -> VendorDecision:
    return gateway.run("VENDOR_CREATE", VENDOR_AGENT, lambda workflow: workflow.create(proposal),
                       idempotency_key=key, payload=proposal.model_dump(mode="json"), success_status=201)


@router.get("/vendors", summary="List tenant vendors")
def list_vendors(
    tenant_id: Identifier, caller: Caller, db: Database,
    status: VendorStatus | None = None, limit: Limit = 100, offset: Offset = 0,
) -> list[VendorRead]:
    caller.require_tenant(tenant_id)
    query = vendors_for(tenant_id)
    if status is not None:
        query = query.where(Vendor.status == status)
    rows = db.scalars(query.order_by(Vendor.created_at, Vendor.vendor_id).limit(limit).offset(offset))
    return [VendorRead.model_validate(row) for row in rows]


@router.get("/vendors/{vendor_id}", summary="Read a vendor's current status")
def read_vendor(tenant_id: Identifier, vendor_id: UUID, caller: Caller, db: Database) -> VendorRead:
    caller.require_tenant(tenant_id)
    return VendorRead.model_validate(get_vendor(db, tenant_id, vendor_id))


@router.put("/vendors/{vendor_id}", responses=WRITE_ERRORS, summary="Replace an onboarding profile")
def update_vendor(vendor_id: UUID, proposal: VendorProposal, gateway: VendorWrite) -> VendorDecision:
    return gateway.run("VENDOR_UPDATE", VENDOR_AGENT, lambda workflow: workflow.update(proposal),
                       vendor_id=vendor_id)


@router.post("/vendors/{vendor_id}/duplicate-screening", responses=WRITE_ERRORS, summary="Screen duplicate candidates")
def duplicate_screening(vendor_id: UUID, gateway: VendorWrite) -> VendorDecision:
    return gateway.run("VENDOR_SCREEN", VENDOR_AGENT, lambda workflow: workflow.screen(), vendor_id=vendor_id)


@router.get("/vendors/{vendor_id}/evidence", summary="List evidence metadata for a verifier or reviewer")
def list_evidence(
    tenant_id: Identifier, vendor_id: UUID, caller: Caller, db: Database,
) -> list[EvidenceRead]:
    caller.require_tenant(tenant_id)
    if not (VERIFIER.allows(caller) or REVIEWER.allows(caller)):
        raise HTTPException(403, "Vendor verifier or reviewer required")
    return read_evidence(db, get_vendor(db, tenant_id, vendor_id))


@router.post("/vendors/{vendor_id}/evidence", responses=WRITE_ERRORS, summary="Submit an opaque evidence reference")
def submit_evidence(vendor_id: UUID, evidence: EvidenceSubmission, gateway: VendorWrite) -> VendorDecision:
    return gateway.run("VENDOR_EVIDENCE_SUBMIT", VENDOR_AGENT, lambda workflow: workflow.submit(evidence),
                       vendor_id=vendor_id)


@router.post("/vendors/{vendor_id}/evidence/{evidence_id}/verification", responses=WRITE_ERRORS,
             summary="Record a human verifier's evidence attestation")
def verify_evidence(
    vendor_id: UUID, evidence_id: UUID, attestation: EvidenceVerification, gateway: VendorWrite,
) -> VendorDecision:
    return gateway.run("VENDOR_EVIDENCE_VERIFY", VERIFIER, lambda workflow: workflow.attest(evidence_id, attestation),
                       vendor_id=vendor_id)


@router.post("/vendors/{vendor_id}/verification", responses=WRITE_ERRORS, summary="Evaluate vendor verification")
def verify_vendor(vendor_id: UUID, gateway: VendorWrite) -> VendorDecision:
    return gateway.run("VENDOR_VERIFY", VENDOR_AGENT, lambda workflow: workflow.assess(), vendor_id=vendor_id)


@router.post("/vendors/{vendor_id}/activation", responses=WRITE_ERRORS, summary="Evaluate and execute vendor activation")
def activate_vendor(vendor_id: UUID, key: IdempotencyKey, gateway: VendorWrite) -> VendorDecision:
    return gateway.run("VENDOR_ACTIVATE", VENDOR_AGENT, lambda workflow: workflow.assess(activation=True),
                       vendor_id=vendor_id, idempotency_key=key, payload=str(vendor_id))


@router.post("/vendors/{vendor_id}/suspension", responses=WRITE_ERRORS, summary="Suspend an active vendor")
def suspend_vendor(vendor_id: UUID, request: ReasonRequest, gateway: VendorWrite) -> VendorDecision:
    return gateway.run("VENDOR_SUSPEND", ADMIN, lambda workflow: workflow.suspend(),
                       vendor_id=vendor_id, audit_note=request.reason)


@router.post("/vendors/{vendor_id}/bank-change", responses=WRITE_ERRORS, summary="Require new beneficiary verification")
def change_vendor_bank(vendor_id: UUID, request: ReasonRequest, gateway: VendorWrite) -> VendorDecision:
    return gateway.run("VENDOR_BANK_CHANGE", ADMIN, lambda workflow: workflow.begin_bank_change(),
                       vendor_id=vendor_id, audit_note=request.reason)


@router.get("/vendor-review-cases", summary="List vendor review cases")
def list_review_cases(
    tenant_id: Identifier, caller: Caller, db: Database,
    status: ReviewStatus = "OPEN", limit: Limit = 100, offset: Offset = 0,
) -> list[ReviewRead]:
    require_reviewer(caller, tenant_id)
    query = review_cases_for(tenant_id).where(VendorReviewCase.status == status)
    rows = db.scalars(query.order_by(VendorReviewCase.created_at, VendorReviewCase.case_id).limit(limit).offset(offset))
    return [ReviewRead.model_validate(row) for row in rows]


@router.get("/vendor-review-cases/{case_id}", summary="Inspect a review case and its vendor and evidence")
def read_review_case(tenant_id: Identifier, case_id: UUID, caller: Caller, db: Database) -> ReviewDetail:
    require_reviewer(caller, tenant_id)
    case = get_case(db, tenant_id, case_id)
    vendor = get_vendor(db, tenant_id, case.vendor_id)
    return ReviewDetail(**ReviewRead.model_validate(case).model_dump(),
                        vendor=VendorRead.model_validate(vendor), evidence=read_evidence(db, vendor))


@router.post("/vendor-review-cases/{case_id}/decision", responses=WRITE_ERRORS, summary="Resolve a vendor review case")
def resolve_review_case(case_id: UUID, decision: ReviewDecision, gateway: VendorWrite) -> VendorDecision:
    return gateway.review(case_id, decision)
