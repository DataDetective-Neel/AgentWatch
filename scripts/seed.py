from argparse import ArgumentParser
from pathlib import Path
from secrets import token_urlsafe
from uuid import uuid4

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from backend.app.core.config import Settings
from backend.app.core.database import make_engine
from backend.app.core.security import (
    AGENT_SERVICE, COMPANY_ADMIN, INVOICE_REVIEWER, RECEIPT_VERIFIER, REVIEWER_ROLE, VERIFIER_ROLE, hash_token,
)
from backend.app.models import AgentIdentity, Policy, Role, Tenant, User, UserRole
from backend.app.models.payments import DepartmentApprovalScope
from backend.app.schemas.invoices import InvoicePolicy
from backend.app.schemas.policies import DraftPolicy, PaymentPolicy
from backend.app.schemas.vendors import VendorPolicy
from backend.app.services.policies import activate_version, create_draft, lock_tenant
from scripts.private_tokens import write_new_tokens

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


def grant_roles(db: Session, assignments: tuple[tuple[str, str], ...]) -> None:
    for user_id, role_name in assignments:
        if db.get(Role, (TENANT_ID, role_name)) is None:
            db.add(Role(tenant_id=TENANT_ID, name=role_name))
            db.flush()
        if db.get(UserRole, (TENANT_ID, user_id, role_name)) is None:
            db.add(UserRole(tenant_id=TENANT_ID, user_id=user_id, role_name=role_name))


def seed_vendor_policy(db: Session) -> None:
    lock_tenant(db, TENANT_ID)
    grant_roles(db, (("finance-manager", VERIFIER_ROLE), ("department-manager", REVIEWER_ROLE)))
    if db.get(Policy, (TENANT_ID, "vendor")) is None:
        trace_id = uuid4().hex
        draft = DraftPolicy(configuration=VendorPolicy(mandatory_controls=[
            "identity_verified", "registration_verified", "bank_verified", "duplicate_screening",
        ]))
        version = create_draft(db, TENANT_ID, "vendor", draft, "company-admin", trace_id)
        activate_version(db, TENANT_ID, "vendor", version.version, "company-admin", trace_id)


def seed_invoice_policy(db: Session) -> None:
    lock_tenant(db, TENANT_ID)
    grant_roles(db, (("finance-manager", RECEIPT_VERIFIER), ("department-manager", INVOICE_REVIEWER)))
    if db.get(Policy, (TENANT_ID, "invoice")) is None:
        trace_id = uuid4().hex
        draft = DraftPolicy(configuration=InvoicePolicy(
            allowed_currencies=["INR"], require_bank_verification=True, vendor_verification_max_age_days=365,
            max_invoice_age_days=90, two_way_categories=[], rounding_tolerance_minor=0, unit_price_variance_minor=0,
            receipt_overdelivery_quantity="0", tax_variance_minor=0, due_date_variance_days=0, require_reviewer=False,
        ))
        version = create_draft(db, TENANT_ID, "invoice", draft, "company-admin", trace_id)
        activate_version(db, TENANT_ID, "invoice", version.version, "company-admin", trace_id)


def seed_payment_roles(db: Session) -> dict[str, str]:
    lock_tenant(db, TENANT_ID)
    verifier = "payment-bank-verifier"
    tokens = {}
    if db.get(User, (TENANT_ID, verifier)) is None:
        token = f"aw_user_{token_urlsafe(32)}"
        db.add(User(tenant_id=TENANT_ID, id=verifier, token_hash=hash_token(token)))
        db.flush()
        tokens[verifier] = token
    grant_roles(db, ((verifier, VERIFIER_ROLE),))
    db.execute(insert(DepartmentApprovalScope).values(
        tenant_id=TENANT_ID, reviewer_id="department-manager", purchase_category="materials",
    ).on_conflict_do_nothing())
    return tokens


def main() -> None:
    parser = ArgumentParser(description="Seed Apex Manufacturing in a local development database.")
    parser.add_argument("--token-file", type=Path, default=Path(".env.tokens.json"),
                        help="New private JSON credential file; existing files are never overwritten.")
    args = parser.parse_args()
    settings = Settings()
    if settings.app_env != "development":
        parser.error("Set APP_ENV=development to seed local development credentials.")

    engine = make_engine(settings.database_url)
    written = False
    try:
        sessions = sessionmaker(engine)
        with sessions.begin() as db:
            tokens = seed_apex(db)
            seed_vendor_policy(db)
            seed_invoice_policy(db)
            tokens.update(seed_payment_roles(db))
            if tokens:
                # Issue credentials only to a local file, never terminal or CI logs.
                # File creation failure rolls back identity provisioning as well.
                write_new_tokens(args.token_file, tokens)
                written = True
    except BaseException:
        if written:
            args.token_file.unlink(missing_ok=True)
        raise
    finally:
        engine.dispose()

    print("Apex Manufacturing development data is ready.")
    if tokens:
        print("New development credentials saved to the requested private token file. Only hashes are stored in PostgreSQL.")


if __name__ == "__main__":
    main()
