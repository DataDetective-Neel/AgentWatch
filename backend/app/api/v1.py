from typing import Annotated

from fastapi import APIRouter, HTTPException, Path, Request
from pydantic import BaseModel
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError

from backend.app.api.dashboard import router as dashboard_router
from backend.app.api.invoices import router as invoice_router
from backend.app.api.incidents import router as incident_router
from backend.app.api.payments import router as payment_router
from backend.app.api.reviews import router as review_router
from backend.app.api.risk import router as risk_router
from backend.app.api.vendor_registry import router as vendor_registry_router
from backend.app.api.vendors import router as vendor_router
from backend.app.core.database import Database
from backend.app.core.security import Caller
from backend.app.models import Policy, PolicyVersion, Tenant
from backend.app.schemas.policies import (
    CompanyRead,
    DraftPolicy,
    EvaluationResult,
    Identifier,
    PaymentEvaluation,
    PolicyRead,
    PolicyType,
    PolicyVersionRead,
)
from backend.app.services.policies import (
    activate_version,
    active_version,
    create_draft,
    evaluate_payment,
    policy_configuration,
    versions_for,
)

router = APIRouter(prefix="/api/v1")
tenant_router = APIRouter(prefix="/tenants/{tenant_id}")
VersionNumber = Annotated[int, Path(ge=1, le=2_147_483_647)]


class SessionRead(BaseModel):
    tenant_id: str
    company_name: str
    user_id: str
    roles: list[str]


@router.get("/session", tags=["company"])
def session(caller: Caller, db: Database) -> SessionRead:
    if caller.kind != "human":
        raise HTTPException(403, "The governance console requires a human identity")
    tenant = db.get(Tenant, caller.tenant_id)
    return SessionRead(tenant_id=tenant.id, company_name=tenant.name, user_id=caller.id, roles=sorted(caller.roles))


@router.get("/health/live", tags=["health"])
def liveness() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/health/ready", tags=["health"])
def readiness(db: Database) -> dict[str, str]:
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        raise HTTPException(503, "Database unavailable") from exc
    return {"status": "ready"}


@tenant_router.get("/company", tags=["company"])
def company(tenant_id: Identifier, caller: Caller, db: Database) -> CompanyRead:
    caller.require_tenant(tenant_id)
    tenant = db.get(Tenant, tenant_id)
    if tenant is None:
        raise HTTPException(404, "Tenant not found")
    return CompanyRead.model_validate(tenant)


@tenant_router.get("/policies", tags=["policies"])
def list_policies(tenant_id: Identifier, caller: Caller, db: Database) -> list[PolicyRead]:
    caller.require_tenant(tenant_id)
    policies = db.scalars(select(Policy).where(Policy.tenant_id == tenant_id).order_by(Policy.policy_type))
    result = []
    for policy in policies:
        active = active_version(db, tenant_id, policy.policy_type)
        result.append(PolicyRead(
            policy_type=policy.policy_type,
            active_version=read_version(active) if active is not None else None,
        ))
    return result


@tenant_router.get("/policies/{policy_type}/versions", tags=["policies"])
def policy_history(
    tenant_id: Identifier, policy_type: PolicyType, caller: Caller, db: Database
) -> list[PolicyVersionRead]:
    caller.require_tenant(tenant_id)
    if db.get(Policy, (tenant_id, policy_type)) is None:
        raise HTTPException(404, "Policy not found")
    versions = db.scalars(versions_for(tenant_id, policy_type).order_by(PolicyVersion.version.desc()))
    return [read_version(version) for version in versions]


def read_version(version: PolicyVersion) -> PolicyVersionRead:
    policy_configuration(version)
    return PolicyVersionRead.model_validate(version)


@tenant_router.post("/policies/{policy_type}/versions", status_code=201, tags=["policies"])
def create_policy_draft(
    tenant_id: Identifier, policy_type: PolicyType, draft: DraftPolicy,
    request: Request, caller: Caller, db: Database,
) -> PolicyVersionRead:
    caller.require_tenant(tenant_id)
    caller.require_company_admin()
    version = create_draft(db, tenant_id, policy_type, draft, caller.id, request.state.trace_id)
    result = PolicyVersionRead.model_validate(version)
    db.commit()
    return result


@tenant_router.post("/policies/{policy_type}/versions/{version}/activate", tags=["policies"])
def activate_policy(
    tenant_id: Identifier, policy_type: PolicyType, version: VersionNumber,
    request: Request, caller: Caller, db: Database,
) -> PolicyVersionRead:
    caller.require_tenant(tenant_id)
    caller.require_company_admin()
    activated = activate_version(db, tenant_id, policy_type, version, caller.id, request.state.trace_id)
    result = PolicyVersionRead.model_validate(activated)
    db.commit()
    return result


@router.post("/payments/evaluate", tags=["payments"])
def payment_evaluation(payment: PaymentEvaluation, caller: Caller, db: Database) -> EvaluationResult:
    return evaluate_payment(db, caller, payment)


tenant_router.include_router(vendor_router)
tenant_router.include_router(invoice_router)
tenant_router.include_router(payment_router)
tenant_router.include_router(incident_router)
tenant_router.include_router(review_router)
tenant_router.include_router(vendor_registry_router)
tenant_router.include_router(dashboard_router)
tenant_router.include_router(risk_router)
router.include_router(tenant_router)
