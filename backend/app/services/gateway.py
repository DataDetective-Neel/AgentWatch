from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from json import dumps
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.core.security import Identity
from backend.app.models import AuditEvent, OutboxEvent, PolicyVersion
from backend.app.schemas.gateway import GatewayDecision
from backend.app.schemas.invoices import InvoicePolicy
from backend.app.schemas.policies import PaymentPolicy
from backend.app.schemas.vendors import VendorPolicy
from backend.app.services.policies import active_version, lock_tenant, policy_configuration


def fingerprint(value: object) -> str:
    return sha256(dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True)
class Permission:
    agent_kind: str | None = None
    human_role: str | None = None
    human_roles: frozenset[str] = frozenset()
    system_actor: str | None = None

    def allows(self, caller: Identity) -> bool:
        if caller.kind == "agent":
            return self.agent_kind is not None and caller.agent_kind == self.agent_kind
        if caller.kind == "system":
            return caller.id == self.system_actor
        return self.human_role in caller.roles or bool(self.human_roles & caller.roles)


@dataclass(frozen=True)
class Operation:
    policy_type: str
    action: str
    permission: Permission
    requires_policy: bool = True


@dataclass(frozen=True)
class ExecutionContext:
    version: PolicyVersion | None
    configuration: PaymentPolicy | VendorPolicy | InvoicePolicy | None
    now: datetime


class Gateway:
    def __init__(self, db: Session, caller: Identity, tenant_id: str, trace_id: str):
        self.db = db
        self.caller = caller
        self.tenant_id = tenant_id
        self.trace_id = trace_id

    def execute(
        self,
        operation: Operation,
        result_type: type[GatewayDecision],
        evaluate: Callable[[ExecutionContext], GatewayDecision],
        *,
        idempotency_key: str | None = None,
        payload: object = None,
        subject_agent: Callable[[], str | None] | None = None,
        success_status: int = 200,
        audit_note: str | None = None,
        audit_subject: dict | None = None,
    ) -> tuple[int, GatewayDecision]:
        db, caller = self.db, self.caller
        same_tenant = caller.tenant_id == self.tenant_id
        if same_tenant:
            # Serialize protected writes, candidate reads, policy activation, and replay in the tenant.
            lock_tenant(db, caller.tenant_id)
        now = db.scalar(select(func.clock_timestamp()))
        version = active_version(db, caller.tenant_id, operation.policy_type) if same_tenant else None
        caller_agent = caller.id if caller.kind == "agent" else None
        status = success_status
        saved_key = None
        request_hash = None

        if not same_tenant or not operation.permission.allows(caller):
            status = 403
            reason = "Tenant access denied" if not same_tenant else "Action permission denied"
            result = result_type(decision="REJECT", executed=False, reason=reason, trace_id=self.trace_id)
        else:
            replay = None
            if idempotency_key is not None:
                request_hash = fingerprint(payload)
                actor = (AuditEvent.agent_id == caller.id if caller.kind == "agent"
                         else AuditEvent.actor_id == caller.id)
                replay = db.scalar(select(AuditEvent).where(
                    AuditEvent.tenant_id == caller.tenant_id, actor,
                    AuditEvent.actor_id.is_(None) if caller.kind == "agent" else AuditEvent.actor_id.is_not(None),
                    AuditEvent.action == operation.action, AuditEvent.idempotency_key == idempotency_key,
                ))
                if replay is not None and replay.request_fingerprint == request_hash:
                    return replay.details["http_status"], result_type.model_validate(replay.details["result"])
                if replay is None:
                    saved_key = idempotency_key
            if replay is not None:
                status = 409
                result = result_type(decision="REJECT", executed=False, trace_id=self.trace_id,
                                     reason="Idempotency key was already used for a different request")
            else:
                try:
                    if version is None and operation.requires_policy:
                        raise HTTPException(503, f"No active {operation.policy_type} policy is available")
                    configuration = policy_configuration(version) if operation.requires_policy else None
                    with db.begin_nested():
                        result = evaluate(ExecutionContext(version, configuration, now))
                except HTTPException as exc:
                    status = exc.status_code
                    if status >= 500:
                        saved_key = None
                    result = result_type(
                        decision="HOLD" if status >= 500 else "REJECT", executed=False,
                        reason=exc.detail, trace_id=self.trace_id,
                    )

        if version is not None:
            result.policy_version = version.version
            result.policy_version_id = version.id
        if same_tenant and audit_subject:
            for name, value in audit_subject.items():
                if getattr(result, name) is None:
                    setattr(result, name, value)
        actor_id = caller.id if caller.kind == "human" else None
        system_actor = caller.id if caller.kind == "system" else None
        agent_id = caller_agent
        if agent_id is None and same_tenant and status != 403 and subject_agent is not None:
            agent_id = subject_agent()
        event_id = uuid4()
        serialized = result.model_dump(mode="json")
        details = {"http_status": status, "result": serialized}
        if audit_note is not None and result.executed:
            details["actor_reason"] = audit_note
        event = AuditEvent(
            id=event_id, tenant_id=caller.tenant_id, actor_id=actor_id, agent_id=agent_id, system_actor=system_actor,
            action=operation.action, occurred_at=now, policy_version_id=result.policy_version_id,
            trace_id=self.trace_id, outcome=result.decision,
            details=details, idempotency_key=saved_key,
            request_fingerprint=request_hash if saved_key is not None else None,
        )
        db.add(event)
        db.flush()
        db.add(OutboxEvent(
            event_id=event_id, tenant_id=caller.tenant_id, event_type=operation.action, occurred_at=now,
            payload=serialized | {
                "event_id": str(event_id), "tenant_id": caller.tenant_id, "actor_id": actor_id,
                "agent_id": agent_id, "action": operation.action, "occurred_at": now.isoformat(),
                **({"system_actor": system_actor} if system_actor else {}),
            },
        ))
        db.commit()
        return status, result
