from datetime import datetime
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.core.security import Identity
from backend.app.models import AgentIdentity, AuditEvent, OutboxEvent, Policy, PolicyVersion, Tenant
from backend.app.policies.payments import amount_requirement
from backend.app.schemas.invoices import InvoicePolicy
from backend.app.schemas.policies import DraftPolicy, EvaluationResult, PaymentEvaluation, PaymentPolicy
from backend.app.schemas.vendors import VendorPolicy


POLICY_SCHEMAS = {"payment": PaymentPolicy, "vendor": VendorPolicy, "invoice": InvoicePolicy}


def versions_for(tenant_id: str, policy_type: str):
    return select(PolicyVersion).where(
        PolicyVersion.tenant_id == tenant_id,
        PolicyVersion.policy_type == policy_type,
    )


def active_version(db: Session, tenant_id: str, policy_type: str) -> PolicyVersion | None:
    return db.execute(versions_for(tenant_id, policy_type).where(
        PolicyVersion.status == "active",
        PolicyVersion.effective_at <= func.statement_timestamp(),
    )).scalar_one_or_none()


def policy_configuration(version: PolicyVersion) -> PaymentPolicy | VendorPolicy | InvoicePolicy:
    try:
        return POLICY_SCHEMAS[version.policy_type].model_validate(version.configuration)
    except (KeyError, ValidationError) as exc:
        raise HTTPException(503, f"{version.policy_type.capitalize()} policy configuration is unavailable") from exc


def record_policy_change(
    db: Session,
    version: PolicyVersion,
    *,
    actor_id: str,
    action: str,
    timestamp: datetime,
    trace_id: str,
    retired: PolicyVersion | None = None,
) -> None:
    event_id = uuid4()
    event = AuditEvent(
        id=event_id,
        tenant_id=version.tenant_id,
        actor_id=actor_id,
        action=action,
        occurred_at=timestamp,
        policy_version_id=version.id,
        trace_id=trace_id,
        outcome="SUCCEEDED",
    )
    db.add(event)
    db.flush()
    payload = {
        "event_id": str(event_id),
        "tenant_id": version.tenant_id,
        "actor_id": actor_id,
        "action": action,
        "occurred_at": timestamp.isoformat(),
        "policy_type": version.policy_type,
        "policy_version": version.version,
        "policy_version_id": str(version.id),
        "trace_id": trace_id,
        "outcome": event.outcome,
    }
    if retired is not None:
        payload["retired_policy_version_id"] = str(retired.id)
    db.add(OutboxEvent(
        event_id=event_id,
        tenant_id=version.tenant_id,
        event_type=action,
        occurred_at=timestamp,
        payload=payload,
    ))


def lock_tenant(db: Session, tenant_id: str) -> None:
    # Lock the tenant even when its first policy has not been created yet.
    if db.scalar(select(Tenant.id).where(Tenant.id == tenant_id).with_for_update()) is None:
        raise HTTPException(404, "Tenant not found")


def create_draft(
    db: Session, tenant_id: str, policy_type: str, draft: DraftPolicy, actor_id: str, trace_id: str
) -> PolicyVersion:
    if not isinstance(draft.configuration, POLICY_SCHEMAS[policy_type]):
        raise HTTPException(422, "Configuration does not match the policy type")
    lock_tenant(db, tenant_id)
    if db.get(Policy, (tenant_id, policy_type)) is None:
        db.add(Policy(tenant_id=tenant_id, policy_type=policy_type))
        db.flush()

    latest = db.scalar(versions_for(tenant_id, policy_type).order_by(PolicyVersion.version.desc()).limit(1))
    now = db.scalar(select(func.clock_timestamp()))
    version = PolicyVersion(
        tenant_id=tenant_id,
        policy_type=policy_type,
        version=latest.version + 1 if latest else 1,
        configuration=draft.configuration.model_dump(mode="json"),
        effective_at=draft.effective_at or now,
        created_by=actor_id,
        status="draft",
    )
    db.add(version)
    db.flush()
    record_policy_change(db, version, actor_id=actor_id, action="POLICY_DRAFT_CREATED",
                         timestamp=now, trace_id=trace_id)
    return version


def activate_version(
    db: Session, tenant_id: str, policy_type: str, number: int, actor_id: str, trace_id: str
) -> PolicyVersion:
    lock_tenant(db, tenant_id)
    versions = versions_for(tenant_id, policy_type)
    version = db.scalar(versions.where(PolicyVersion.version == number))
    if version is None:
        raise HTTPException(404, "Policy version not found")

    policy_configuration(version)
    if version.status == "active":
        return version
    if version.status != "draft":
        raise HTTPException(409, "Only draft versions can be activated")

    now = db.scalar(select(func.clock_timestamp()))
    if version.effective_at > now:
        raise HTTPException(409, "The draft's effective date has not arrived")

    current = db.scalar(versions.where(PolicyVersion.status == "active"))
    if current is not None:
        if current.version >= version.version or current.effective_at > now:
            raise HTTPException(409, "The draft cannot supersede the current active version")
        current.status = "retired"
        current.retired_at = now
        db.flush()  # Free the unique active slot before updating the next version.

    version.status = "active"
    version.effective_at = now
    db.flush()
    record_policy_change(db, version, actor_id=actor_id, action="POLICY_VERSION_ACTIVATED",
                         timestamp=now, trace_id=trace_id, retired=current)
    return version


def evaluate_payment(db: Session, caller: Identity, payment: PaymentEvaluation) -> EvaluationResult:
    caller.require_tenant(payment.tenant_id)
    if caller.kind == "agent" and caller.id != payment.agent_id:
        raise HTTPException(403, "Agent identity does not match authenticated caller")

    agent = db.get(AgentIdentity, (caller.tenant_id, payment.agent_id))
    if agent is None:
        raise HTTPException(404, "Agent not found")
    if agent.kind != "payment":
        raise HTTPException(403, "Payment evaluation requires a registered Payment Agent")

    version = active_version(db, caller.tenant_id, "payment")
    if version is None:
        raise HTTPException(503, "No active payment policy is available")

    configuration = policy_configuration(version)
    roles, reason = amount_requirement(configuration, payment.amount_minor)
    return EvaluationResult(
        decision="REQUIRES_APPROVAL" if roles else "NO_AMOUNT_APPROVAL_REQUIRED",
        required_roles=roles,
        caller_approval_roles=[
            role for role in roles if caller.kind == "human" and role in caller.roles
        ],
        mandatory_controls=configuration.mandatory_controls,
        policy_version=version.version,
        policy_version_id=version.id,
        reason=reason,
    )
