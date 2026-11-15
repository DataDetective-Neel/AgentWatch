from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.api.reviews import ReviewCaseRead, vendor_case
from backend.app.api.vendors import Limit, Offset
from backend.app.core.database import Database
from backend.app.core.security import REVIEWER_ROLE, VERIFIER_ROLE, Caller, Identity
from backend.app.models import AuditEvent
from backend.app.models.vendors import Vendor, VendorAlias, VendorBankAccount, VendorReviewCase
from backend.app.schemas.policies import Identifier
from backend.app.schemas.vendors import DuplicateMatch, VendorRead, VendorStatus
from backend.app.services.dashboard import result_value
from backend.app.services.policies import active_version, policy_configuration
from backend.app.services.vendors import EVIDENCE_CONTROLS, current_vendor_evidence, get_vendor, review_cases_for, vendors_for

router = APIRouter(tags=["vendor registry"])
SCREENED_ACTIONS = ("VENDOR_CREATE", "VENDOR_UPDATE", "VENDOR_SCREEN", "VENDOR_EVIDENCE_SUBMIT",
                    "VENDOR_EVIDENCE_VERIFY", "VENDOR_VERIFY", "VENDOR_ACTIVATE", "VENDOR_REVIEW_DECISION")


class ScreeningRead(BaseModel):
    bank_status: str
    duplicate_status: str
    pending_evidence: list[str]
    open_review_case_id: UUID | None


class VendorRow(VendorRead, ScreeningRead):
    pass


class VendorPage(BaseModel):
    items: list[VendorRow]
    total: int
    limit: int
    offset: int


class AliasRead(BaseModel):
    alias_name: str
    alias_type: str


class VendorScreening(ScreeningRead):
    aliases: list[AliasRead]
    beneficiary_reference: str | None
    bank_account_version: int | None
    review_cases: list[ReviewCaseRead]
    matches: list[DuplicateMatch] | None


def require_human(caller: Identity, tenant_id: str) -> None:
    caller.require_tenant(tenant_id)
    if caller.kind != "human":
        raise HTTPException(403, "Vendor registry requires a human identity")


def required_evidence(db: Session, tenant_id: str) -> list[str]:
    version = active_version(db, tenant_id, "vendor")
    if version is None:
        return []
    configuration = policy_configuration(version)
    return [kind for control, kind in EVIDENCE_CONTROLS.items() if control in configuration.mandatory_controls]


def screening(db: Session, vendor: Vendor, required: list[str]):
    evidence = current_vendor_evidence(db, vendor)
    bank = evidence.get("BANK")
    account = db.scalar(select(VendorBankAccount).where(
        VendorBankAccount.tenant_id == vendor.tenant_id, VendorBankAccount.vendor_id == vendor.vendor_id,
        VendorBankAccount.evidence_id == bank.evidence_id,
    )) if bank and bank.verification_status == "VERIFIED" else None
    open_case = db.scalar(review_cases_for(vendor.tenant_id).where(
        VendorReviewCase.vendor_id == vendor.vendor_id, VendorReviewCase.status == "OPEN",
    ))
    row = db.scalar(select(AuditEvent.details).where(
        AuditEvent.tenant_id == vendor.tenant_id, result_value("vendor_id") == str(vendor.vendor_id),
        AuditEvent.action.in_(SCREENED_ACTIONS), result_value("verification_version") == str(vendor.verification_version),
        result_value("reason").not_in(("Vendor is already active", "Evidence reference already submitted")),
    ).order_by(AuditEvent.occurred_at.desc(), AuditEvent.id.desc()).limit(1))
    matches = open_case.matches if open_case else row["result"].get("matches", []) if row else None
    status = ("REVIEW_REQUIRED" if open_case else "CANDIDATES_FOUND" if matches else
              "NO_MATCH_FOUND" if matches is not None else "NOT_SCREENED")
    summary = ScreeningRead(
        bank_status=bank.verification_status if bank else "MISSING", duplicate_status=status,
        pending_evidence=[kind for kind in required if kind not in evidence or
                          evidence[kind].verification_status != "VERIFIED" or (kind == "BANK" and account is None)],
        open_review_case_id=open_case.case_id if open_case else None,
    )
    return summary, account, matches


@router.get("/dashboard/vendors")
def vendor_register(tenant_id: Identifier, caller: Caller, db: Database, status: VendorStatus | None = None,
                    limit: Limit = 30, offset: Offset = 0) -> VendorPage:
    require_human(caller, tenant_id)
    query = vendors_for(tenant_id)
    if status is not None:
        query = query.where(Vendor.status == status)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    required = required_evidence(db, tenant_id)
    vendors = db.scalars(query.order_by(Vendor.updated_at.desc(), Vendor.vendor_id).limit(limit).offset(offset))
    return VendorPage(items=[VendorRow(**VendorRead.model_validate(vendor).model_dump(),
                                      **screening(db, vendor, required)[0].model_dump()) for vendor in vendors],
                      total=total, limit=limit, offset=offset)


@router.get("/dashboard/vendors/{vendor_id}/screening")
def vendor_screening(tenant_id: Identifier, vendor_id: UUID, caller: Caller, db: Database) -> VendorScreening:
    require_human(caller, tenant_id)
    vendor = get_vendor(db, tenant_id, vendor_id)
    summary, account, matches = screening(db, vendor, required_evidence(db, tenant_id))
    aliases = db.execute(select(VendorAlias.alias_name, VendorAlias.alias_type).where(
        VendorAlias.tenant_id == tenant_id, VendorAlias.vendor_id == vendor_id,
    ).order_by(VendorAlias.alias_name, VendorAlias.alias_id))
    cases = db.scalars(review_cases_for(tenant_id).where(VendorReviewCase.vendor_id == vendor_id).order_by(
        VendorReviewCase.created_at.desc(), VendorReviewCase.case_id).limit(30))
    show_reference = account is not None and bool(caller.roles & {VERIFIER_ROLE, REVIEWER_ROLE})
    return VendorScreening(
        **summary.model_dump(), aliases=[AliasRead(alias_name=name, alias_type=kind) for name, kind in aliases],
        beneficiary_reference=f"••••{account.masked_account_reference[-4:]}" if show_reference else None,
        bank_account_version=account.bank_account_version if account is not None else None,
        review_cases=[vendor_case(db, caller, row) for row in cases],
        matches=matches if REVIEWER_ROLE in caller.roles else None,
    )
