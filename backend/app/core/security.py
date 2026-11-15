from dataclasses import dataclass
from hashlib import sha256
from logging import getLogger
from typing import Annotated, Literal

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select

from backend.app.core.database import Database
from backend.app.models import AgentIdentity, User, UserRole

COMPANY_ADMIN = "COMPANY_ADMIN"
AGENT_SERVICE = "AGENT_SERVICE"
VERIFIER_ROLE = "VENDOR_VERIFIER"
REVIEWER_ROLE = "VENDOR_REVIEWER"
INVOICE_REVIEWER = "INVOICE_REVIEWER"
RECEIPT_VERIFIER = "RECEIPT_VERIFIER"
bearer = HTTPBearer(auto_error=False, description="Local development bearer token")
logger = getLogger(__name__)


@dataclass(frozen=True)
class Identity:
    tenant_id: str
    id: str
    kind: Literal["human", "agent", "system"]
    roles: frozenset[str]
    agent_kind: str | None = None

    def require_tenant(self, tenant_id: str) -> None:
        if self.tenant_id != tenant_id:
            raise HTTPException(403, "Tenant access denied")

    def require_company_admin(self) -> None:
        if self.kind != "human" or COMPANY_ADMIN not in self.roles:
            raise HTTPException(403, "Company administrator required")


def hash_token(token: str) -> str:
    return sha256(token.encode("utf-8")).hexdigest()


def authentication_failed(request: Request) -> HTTPException:
    logger.warning("event=authentication_failed trace_id=%s", request.state.trace_id)
    return HTTPException(401, "Valid bearer token required", headers={"WWW-Authenticate": "Bearer"})


def authenticate(
    request: Request,
    db: Database,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> Identity:
    # shortcut: static local bearer tokens, replace with enterprise identity before deployment.
    if request.app.state.settings.app_env != "development" or credentials is None:
        raise authentication_failed(request)

    token = credentials.credentials
    if len(token) > 128:
        raise authentication_failed(request)
    digest = hash_token(token)
    if token.startswith("aw_agent_"):
        agent = db.scalar(select(AgentIdentity).where(AgentIdentity.token_hash == digest))
        if agent is not None:
            return Identity(agent.tenant_id, agent.id, "agent", frozenset({AGENT_SERVICE}), agent.kind)
    elif token.startswith("aw_user_"):
        user = db.scalar(select(User).where(User.token_hash == digest))
        if user is not None:
            roles = db.scalars(select(UserRole.role_name).where(
                UserRole.tenant_id == user.tenant_id, UserRole.user_id == user.id
            ))
            return Identity(user.tenant_id, user.id, "human", frozenset(roles))
    raise authentication_failed(request)


Caller = Annotated[Identity, Depends(authenticate)]
