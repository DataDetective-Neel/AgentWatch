from argparse import ArgumentParser
from secrets import token_urlsafe
from uuid import uuid4

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from backend.app.core.config import Settings
from backend.app.core.database import make_engine
from backend.app.core.security import AGENT_SERVICE, COMPANY_ADMIN, REVIEWER_ROLE, VERIFIER_ROLE, hash_token
from backend.app.models import AgentIdentity, Policy, Role, Tenant, User, UserRole
from backend.app.schemas.policies import DraftPolicy, PaymentPolicy
from backend.app.schemas.vendors import VendorPolicy
from backend.app.services.policies import activate_version, create_draft, lock_tenant

TENANT_ID = "apex-manufacturing"
HUMANS = {
    "company-admin": COMPANY_ADMIN,
    "department-manager": "DEPARTMENT_MANAGER",
    "finance-manager": "FINANCE_MANAGER",
    "cfo": "CFO",
    "auditor": "AUDITOR",
}
AGENTS = {
    "vendor-agent-01": "vendor",
    "invoice-agent-01": "invoice",
    "payment-agent-01": "payment",
}


def seed_apex(db: Session) -> dict[str, str]:
    tokens = {}
    db.execute(insert(Tenant).values(id=TENANT_ID, name="Apex Manufacturing Pvt. Ltd.")
               .on_conflict_do_nothing())
    lock_tenant(db, TENANT_ID)

    for role in (*HUMANS.values(), AGENT_SERVICE):
        if db.get(Role, (TENANT_ID, role)) is None:
            db.add(Role(tenant_id=TENANT_ID, name=role))
    db.flush()

    for user_id, role in HUMANS.items():
        if db.get(User, (TENANT_ID, user_id)) is None:
            token = f"aw_user_{token_urlsafe(32)}"
            db.add(User(tenant_id=TENANT_ID, id=user_id, token_hash=hash_token(token)))
            db.flush()
            db.add(UserRole(tenant_id=TENANT_ID, user_id=user_id, role_name=role))
            tokens[user_id] = token

    for agent_id, kind in AGENTS.items():
        if db.get(AgentIdentity, (TENANT_ID, agent_id)) is None:
            token = f"aw_agent_{token_urlsafe(32)}"
            db.add(AgentIdentity(tenant_id=TENANT_ID, id=agent_id, kind=kind, token_hash=hash_token(token)))
            tokens[agent_id] = token

    if db.get(Policy, (TENANT_ID, "payment")) is None:
        trace_id = uuid4().hex
        draft = DraftPolicy(configuration=PaymentPolicy(
            currency="INR",
            automatic_max_minor=5_000_000,
            department_manager_max_minor=50_000_000,
            finance_manager_max_minor=200_000_000,
            mandatory_controls=[
                "invoice_verified", "purchase_order_matched", "receipt_verified",
                "vendor_verified", "no_duplicate_payment",
            ],
        ))
        version = create_draft(db, TENANT_ID, "payment", draft, "company-admin", trace_id)
        activate_version(db, TENANT_ID, "payment", version.version, "company-admin", trace_id)
    return tokens


def seed_vendor_policy(db: Session) -> None:
    lock_tenant(db, TENANT_ID)
    for user_id, role_name in (("finance-manager", VERIFIER_ROLE), ("department-manager", REVIEWER_ROLE)):
        if db.get(Role, (TENANT_ID, role_name)) is None:
            db.add(Role(tenant_id=TENANT_ID, name=role_name))
            db.flush()
        if db.get(UserRole, (TENANT_ID, user_id, role_name)) is None:
            db.add(UserRole(tenant_id=TENANT_ID, user_id=user_id, role_name=role_name))
    if db.get(Policy, (TENANT_ID, "vendor")) is None:
        trace_id = uuid4().hex
        draft = DraftPolicy(configuration=VendorPolicy(mandatory_controls=[
            "identity_verified", "registration_verified", "bank_verified", "duplicate_screening",
        ]))
        version = create_draft(db, TENANT_ID, "vendor", draft, "company-admin", trace_id)
        activate_version(db, TENANT_ID, "vendor", version.version, "company-admin", trace_id)


def main() -> None:
    parser = ArgumentParser(description="Seed Apex Manufacturing in a local development database.")
    parser.parse_args()
    settings = Settings()
    if settings.app_env != "development":
        parser.error("Set APP_ENV=development to seed local development credentials.")

    engine = make_engine(settings.database_url)
    try:
        sessions = sessionmaker(engine)
        with sessions.begin() as db:
            tokens = seed_apex(db)
            seed_vendor_policy(db)
    finally:
        engine.dispose()

    print("Apex Manufacturing development data is ready.")
    if tokens:
        print("Save these development bearer tokens now. Only hashes are stored.")
        for identity, token in tokens.items():
            print(f"{identity}: {token}")


if __name__ == "__main__":
    main()
