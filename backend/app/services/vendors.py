from datetime import datetime
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from backend.app.core.security import Identity
from backend.app.models.vendors import Vendor, VendorAlias, VendorBankAccount, VendorEvidence, VendorReviewCase
from backend.app.schemas.vendors import (
    DuplicateMatch, EvidenceSubmission, EvidenceVerification, ReviewDecision, VendorDecision,
    VendorPolicy, VendorProposal, VendorStatus,
)
from backend.app.services.gateway import ExecutionContext, fingerprint
from backend.app.services.vendor_duplicates import normalize_text, screen_duplicates


EVIDENCE_CONTROLS = {
    "identity_verified": "IDENTITY",
    "registration_verified": "REGISTRATION",
    "bank_verified": "BANK",
}
TRANSITIONS = {
    "DRAFT": {"PENDING_VERIFICATION", "PENDING_REVIEW"},
    "PENDING_VERIFICATION": {"PENDING_REVIEW", "VERIFIED", "REJECTED"},
    "PENDING_REVIEW": {"PENDING_VERIFICATION", "VERIFIED", "REJECTED"},
    "VERIFIED": {"PENDING_VERIFICATION", "PENDING_REVIEW", "ACTIVE", "REJECTED"},
    "ACTIVE": {"SUSPENDED", "PENDING_VERIFICATION"},
    "REJECTED": set(),
    "SUSPENDED": set(),
}


def vendors_for(tenant_id: str):
    return select(Vendor).where(Vendor.tenant_id == tenant_id)


def get_vendor(db: Session, tenant_id: str, vendor_id: UUID) -> Vendor:
    vendor = db.get(Vendor, (tenant_id, vendor_id))
    if vendor is None:
        raise HTTPException(404, "Vendor not found")
    return vendor


def get_case(db: Session, tenant_id: str, case_id: UUID) -> VendorReviewCase:
    case = db.get(VendorReviewCase, (tenant_id, case_id))
    if case is None:
        raise HTTPException(404, "Review case not found")
    return case


def evidence_for(vendor: Vendor):
    return select(VendorEvidence).where(
        VendorEvidence.tenant_id == vendor.tenant_id, VendorEvidence.vendor_id == vendor.vendor_id,
    )


def current_vendor_evidence(db: Session, vendor: Vendor) -> dict[str, VendorEvidence]:
    rows = db.scalars(evidence_for(vendor).where(
        VendorEvidence.verification_version == vendor.verification_version,
        VendorEvidence.superseded_at.is_(None),
    ).order_by(VendorEvidence.evidence_type))
    return {row.evidence_type: row for row in rows}


def trusted_bank(db: Session, evidence: VendorEvidence) -> bool:
    return db.scalar(select(VendorBankAccount.account_ref_id).where(
        VendorBankAccount.tenant_id == evidence.tenant_id,
        VendorBankAccount.vendor_id == evidence.vendor_id,
        VendorBankAccount.evidence_id == evidence.evidence_id,
        VendorBankAccount.verification_version == evidence.verification_version,
        VendorBankAccount.verification_status == "VERIFIED",
    )) is not None


def review_cases_for(tenant_id: str):
    return select(VendorReviewCase).where(VendorReviewCase.tenant_id == tenant_id)


class VendorWorkflow:
    def __init__(self, db: Session, caller: Identity, trace_id: str):
        self.db = db
        self.caller = caller
        self.trace_id = trace_id
        self.vendor: Vendor | None = None

    def for_vendor(self, vendor_id: UUID) -> None:
        vendor = get_vendor(self.db, self.caller.tenant_id, vendor_id)
        self.vendor = vendor
        if self.caller.kind == "agent" and vendor.submitted_by != self.caller.id:
            raise HTTPException(403, "Vendor is assigned to another agent")

    def start(self, context: ExecutionContext) -> None:
        self.context = context
        assert isinstance(context.configuration, VendorPolicy)
        self.policy = context.configuration
        self.transitions: list[VendorStatus] = []
        self.case_changed = False

    @property
    def now(self) -> datetime:
        return self.context.now

    def result(self, decision, reason: str, *, executed: bool = False, **details) -> VendorDecision:
        vendor = self.vendor
        return VendorDecision(
            decision=decision, executed=executed or self.case_changed, reason=reason, trace_id=self.trace_id,
            vendor_id=vendor.vendor_id, vendor_status=vendor.status,
            verification_version=vendor.verification_version, transitions=self.transitions, **details,
        )

    def transition(self, target: VendorStatus) -> None:
        vendor = self.vendor
        if target == vendor.status:
            return
        if target not in TRANSITIONS[vendor.status]:
            raise HTTPException(409, f"Vendor cannot transition from {vendor.status} to {target}")
        vendor.status = target
        vendor.updated_at = self.now
        self.transitions.append(target)

    def require_onboarding(self) -> None:
        if self.vendor.status not in ("PENDING_VERIFICATION", "PENDING_REVIEW", "VERIFIED"):
            raise HTTPException(409, f"Vendor in {self.vendor.status} cannot change onboarding data")

    def profile(self, proposal: VendorProposal):
        fields = proposal.model_dump(exclude={"aliases"})
        fields["normalized_name"] = normalize_text(proposal.legal_name)
        aliases = {
            (normalize_text(alias.alias_name), alias.alias_type): alias.alias_name
            for alias in proposal.aliases
        }
        if any(not name for name, _ in aliases):
            raise HTTPException(422, "Alias must contain at least one letter or digit")
        return fields, aliases

    def create(self, proposal: VendorProposal) -> VendorDecision:
        fields, aliases = self.profile(proposal)
        self.vendor = Vendor(
            tenant_id=self.caller.tenant_id, submitted_by=self.caller.id, status="DRAFT",
            updated_at=self.now, verification_version=1, **fields,
        )
        self.db.add(self.vendor)
        self.db.flush()
        self.transitions.append("DRAFT")
        self.set_aliases(aliases)
        return self.screen(executed=True, reason="Vendor proposal created")

    def aliases(self):
        vendor = self.vendor
        return select(VendorAlias).where(
            VendorAlias.tenant_id == vendor.tenant_id, VendorAlias.vendor_id == vendor.vendor_id,
        )

    def set_aliases(self, aliases: dict[tuple[str, str], str]) -> None:
        vendor = self.vendor
        self.db.add_all(
            VendorAlias(tenant_id=vendor.tenant_id, vendor_id=vendor.vendor_id, normalized_name=name,
                        alias_type=kind, alias_name=label)
            for (name, kind), label in aliases.items()
        )

    def update(self, proposal: VendorProposal) -> VendorDecision:
        self.require_onboarding()
        vendor = self.vendor
        fields, aliases = self.profile(proposal)
        existing = {(row.normalized_name, row.alias_type): row.alias_name
                    for row in self.db.scalars(self.aliases())}
        if existing == aliases and all(getattr(vendor, name) == value for name, value in fields.items()):
            return self.result("ALLOW", "Vendor profile already matches the proposal")
        for name, value in fields.items():
            setattr(vendor, name, value)
        vendor.verification_version += 1
        vendor.updated_at = self.now
        self.db.execute(delete(VendorAlias).where(self.aliases().whereclause))
        self.set_aliases(aliases)
        self.transition("PENDING_VERIFICATION")
        return self.screen(executed=True, reason="Profile updated. Verification is required again")

    def current_evidence(self) -> dict[str, VendorEvidence]:
        return current_vendor_evidence(self.db, self.vendor)

    def submit(self, submission: EvidenceSubmission) -> VendorDecision:
        self.require_onboarding()
        vendor = self.vendor
        current = self.current_evidence().get(submission.evidence_type)
        if current is not None and current.storage_reference == submission.storage_reference:
            return self.result("ALLOW", "Evidence reference already submitted", evidence_ids=[current.evidence_id])
        existing = self.db.scalar(evidence_for(vendor).where(
            VendorEvidence.evidence_type == submission.evidence_type,
            VendorEvidence.verification_version == vendor.verification_version,
            VendorEvidence.storage_reference == submission.storage_reference,
        ))
        if existing is not None:
            raise HTTPException(409, "Submit a new reference for corrected evidence")
        if current is not None:
            current.superseded_at = self.now
            self.db.flush()

        evidence = VendorEvidence(
            tenant_id=vendor.tenant_id, vendor_id=vendor.vendor_id, verification_version=vendor.verification_version,
            verification_status="PENDING", submitted_at=self.now, **submission.model_dump(),
        )
        self.db.add(evidence)
        vendor.updated_at = self.now
        if vendor.status == "VERIFIED":
            self.transition("PENDING_VERIFICATION")
        screened = self.screen(executed=True, reason="Evidence submitted for verification")
        screened.evidence_ids = [evidence.evidence_id]
        return screened

    def attest(self, evidence_id: UUID, attestation: EvidenceVerification) -> VendorDecision:
        self.require_onboarding()
        vendor = self.vendor
        evidence = next((item for item in self.current_evidence().values() if item.evidence_id == evidence_id), None)
        if evidence is None:
            raise HTTPException(404, "Current evidence not found")
        if evidence.verification_status != "PENDING":
            raise HTTPException(409, "Evidence already has an attestation")
        bank_verified = evidence.evidence_type == "BANK" and attestation.status == "VERIFIED"
        if bank_verified != (attestation.masked_account_reference is not None):
            raise HTTPException(422, "A bank reference is required only for verified bank evidence")

        evidence.verification_status = attestation.status
        evidence.verified_by = self.caller.id
        evidence.verified_at = self.now
        vendor.updated_at = self.now
        if bank_verified:
            last_version = self.db.scalar(select(func.max(VendorBankAccount.bank_account_version)).where(
                VendorBankAccount.tenant_id == vendor.tenant_id, VendorBankAccount.vendor_id == vendor.vendor_id,
            ))
            self.db.add(VendorBankAccount(
                tenant_id=vendor.tenant_id, vendor_id=vendor.vendor_id, evidence_id=evidence_id,
                masked_account_reference=attestation.masked_account_reference, verification_status="VERIFIED",
                verification_version=vendor.verification_version, verified_at=self.now,
                bank_account_version=(last_version or 0) + 1,
            ))
        screened = self.screen(executed=True, reason="Evidence attestation recorded")
        screened.evidence_ids = [evidence_id]
        return screened

    def begin_bank_change(self) -> VendorDecision:
        if self.vendor.status != "ACTIVE":
            raise HTTPException(409, "Bank changes require an active vendor")
        previous = self.current_evidence().get("BANK")
        if previous is not None:
            previous.superseded_at = self.now
        self.transition("PENDING_VERIFICATION")
        return self.result("ALLOW", "Vendor requires a new bank attestation", executed=True,
                           evidence_ids=[previous.evidence_id] if previous else [])

    def review_snapshot(self, matches: list[DuplicateMatch], evidence: dict[str, VendorEvidence]) -> str:
        return fingerprint({
            "verification_version": self.vendor.verification_version,
            "policy_version": str(self.context.version.id),
            "evidence": [(str(row.evidence_id), row.verification_status) for row in evidence.values()],
            "matches": [match.model_dump(mode="json") for match in matches],
        })

    def review_cases(self):
        return review_cases_for(self.vendor.tenant_id).where(VendorReviewCase.vendor_id == self.vendor.vendor_id)

    def review_requirement(self, matches, evidence) -> VendorReviewCase | None:
        snapshot = self.review_snapshot(matches, evidence)
        open_case = self.db.scalar(self.review_cases().where(VendorReviewCase.status == "OPEN"))
        if open_case is not None and open_case.snapshot != snapshot:
            open_case.status = "SUPERSEDED"
            open_case.resolved_at = self.now
            self.case_changed = True
            self.db.flush()
            open_case = None
        required = bool(matches) or "reviewer_clearance" in self.policy.mandatory_controls
        if not required:
            return None

        previous = self.db.scalar(self.review_cases().where(
            VendorReviewCase.snapshot == snapshot, VendorReviewCase.status.in_(("APPROVED", "CHANGES_REQUESTED")),
        ).order_by(VendorReviewCase.resolved_at.desc(), VendorReviewCase.case_id).limit(1))
        if previous is not None:
            return None if previous.status == "APPROVED" else previous
        if open_case is not None:
            return open_case

        case = VendorReviewCase(
            tenant_id=self.vendor.tenant_id, vendor_id=self.vendor.vendor_id,
            policy_version_id=self.context.version.id, verification_version=self.vendor.verification_version,
            snapshot=snapshot, reason="Potential duplicate suppliers" if matches else "Reviewer clearance required",
            status="OPEN", matches=[match.model_dump(mode="json") for match in matches], created_at=self.now,
        )
        self.db.add(case)
        self.db.flush()
        self.case_changed = True
        return case

    def screen(self, *, executed=False, reason="Duplicate screening complete") -> VendorDecision:
        if self.vendor.status != "DRAFT":
            self.require_onboarding()
        matches = screen_duplicates(self.db, self.vendor, self.policy)
        evidence = self.current_evidence()
        case = self.review_requirement(matches, evidence)
        if case is not None:
            self.transition("PENDING_REVIEW" if case.status == "OPEN" else "PENDING_VERIFICATION")
            return self.result("REQUIRES_REVIEW" if case.status == "OPEN" else "HOLD", case.reason,
                               executed=executed or bool(self.transitions), matches=matches, case_id=case.case_id)
        if self.vendor.status in ("DRAFT", "PENDING_REVIEW"):
            self.transition("PENDING_VERIFICATION")
        return self.result("ALLOW", reason, executed=executed or bool(self.transitions), matches=matches)

    def assess(self, *, activation: bool = False, executed: bool = False) -> VendorDecision:
        if self.vendor.status == "ACTIVE":
            return self.result("ALLOW", "Vendor is already active")
        self.require_onboarding()
        matches = screen_duplicates(self.db, self.vendor, self.policy)
        evidence = self.current_evidence()
        case = self.review_requirement(matches, evidence)
        details = {
            "matches": matches, "case_id": case.case_id if case is not None else None,
            "evidence_ids": [row.evidence_id for row in evidence.values()],
        }
        required = self.policy.mandatory_controls
        missing = []
        failed = []
        for control, kind in EVIDENCE_CONTROLS.items():
            if control not in required:
                continue
            row = evidence.get(kind)
            if row is not None and row.verification_status == "FAILED":
                failed.append(control)
            elif row is None or row.verification_status != "VERIFIED" or (kind == "BANK" and not trusted_bank(self.db, row)):
                missing.append(control)

        if case is not None and case.status == "OPEN":
            self.transition("PENDING_REVIEW")
        elif failed or missing or case is not None:
            self.transition("PENDING_VERIFICATION")

        executed = executed or bool(self.transitions)
        if failed:
            return self.result("REJECT", "Verification failed: " + ", ".join(failed),
                               executed=executed, missing_controls=missing, **details)
        if case is not None and case.status == "OPEN":
            return self.result("REQUIRES_REVIEW", case.reason, executed=executed, missing_controls=missing, **details)
        if case is not None:
            return self.result("HOLD", "Reviewer requested additional evidence",
                               executed=executed, missing_controls=missing, **details)
        if missing:
            return self.result("HOLD", "Missing mandatory verification: " + ", ".join(missing),
                               executed=executed, missing_controls=missing, **details)
        if self.active_identity_conflict():
            self.transition("PENDING_VERIFICATION")
            return self.result("REJECT", "An active vendor already uses this GSTIN or registration number",
                               executed=executed or bool(self.transitions), **details)

        self.transition("VERIFIED")
        if activation:
            self.transition("ACTIVE")
        return self.result("ALLOW", "Vendor activated" if activation else "Mandatory verification passed",
                           executed=executed or bool(self.transitions), **details)

    def active_identity_conflict(self) -> bool:
        vendor = self.vendor
        identity = Vendor.registration_number == vendor.registration_number
        if vendor.gstin is not None:
            identity |= Vendor.gstin == vendor.gstin
        return self.db.scalar(select(Vendor.vendor_id).where(
            Vendor.tenant_id == vendor.tenant_id, Vendor.vendor_id != vendor.vendor_id,
            Vendor.status == "ACTIVE", identity,
        ).limit(1)) is not None

    def decide(self, case: VendorReviewCase, decision: ReviewDecision) -> VendorDecision:
        self.require_onboarding()
        if case.status != "OPEN":
            raise HTTPException(409, "Review case is already resolved")
        matches = screen_duplicates(self.db, self.vendor, self.policy)
        evidence = self.current_evidence()
        if decision.decision == "APPROVE" and any(row.verified_by == self.caller.id for row in evidence.values()):
            raise HTTPException(403, "A verifier cannot approve their own attestation")
        if case.snapshot != self.review_snapshot(matches, evidence):
            raise HTTPException(409, "Review snapshot changed. Run duplicate screening before reviewing again")

        case.status = {"APPROVE": "APPROVED", "REJECT": "REJECTED",
                       "REQUEST_EVIDENCE": "CHANGES_REQUESTED"}[decision.decision]
        case.assigned_reviewer = self.caller.id
        case.decision_reason = decision.reason
        case.resolved_at = self.now
        if decision.decision == "APPROVE":
            return self.assess(executed=True)
        rejected = decision.decision == "REJECT"
        self.transition("REJECTED" if rejected else "PENDING_VERIFICATION")
        return self.result("REJECT" if rejected else "HOLD",
                           "Reviewer rejected onboarding" if rejected else "Reviewer requested additional evidence",
                           executed=True, matches=matches, case_id=case.case_id,
                           evidence_ids=[row.evidence_id for row in evidence.values()])

    def suspend(self) -> VendorDecision:
        self.transition("SUSPENDED")
        return self.result("ALLOW", "Vendor suspended", executed=bool(self.transitions))
