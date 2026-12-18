"""Seed a separate tenant with deterministic, synthetic governance history."""

from argparse import ArgumentParser
from datetime import UTC, date, datetime, time, timedelta
from random import Random
from secrets import token_urlsafe
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from backend.app.core.config import Settings
from backend.app.core.database import make_engine
from backend.app.core.security import COMPANY_ADMIN, hash_token
from backend.app.models import AgentIdentity, AuditEvent, OutboxEvent, Role, Tenant, User, UserRole

DEMO_TENANT = "apex-synthetic-analytics"
ADMIN = "synthetic-admin"
DEFAULT_START = date(2026, 10, 16)


def history(seed: int, start: date):
    random = Random(seed)
    start_at = datetime.combine(start, time(9), UTC)
    keys = f"agentwatch:{DEMO_TENANT}:{seed}:{start.isoformat()}:"
    rows = []

    def key(label):
        return str(uuid5(NAMESPACE_URL, keys + label))

    def event(label, day, minute, action, *, vendor=None, invoice=None, payment=None, actor=None,
              decision="ALLOW", executed=True, **fields):
        occurred = start_at + timedelta(days=day, minutes=minute)
        event_id = key(label)
        kind = action.split("_", 1)[0].lower()
        references = {f"{kind}_id": key(identifier) for kind, identifier in (
            ("vendor", vendor), ("invoice", invoice), ("payment", payment),
        ) if identifier is not None}
        result = references | {"executed": executed} | fields
        audit = {"id": event_id, "tenant_id": DEMO_TENANT, "action": action, "occurred_at": occurred,
                 "actor_id": actor, "agent_id": f"{kind}-agent-01", "trace_id": event_id.replace("-", ""),
                 "outcome": decision, "details": {"result": result}}
        payload = result | {"event_id": event_id, "tenant_id": DEMO_TENANT, "action": action,
                            "trace_id": audit["trace_id"], "occurred_at": occurred.isoformat()}
        rows.append((audit, {"event_id": event_id, "tenant_id": DEMO_TENANT, "event_type": action,
                             "occurred_at": occurred, "payload": payload}))

    def onboard(vendor, day):
        event(vendor + "-created", day, 0, "VENDOR_CREATE", vendor=vendor, vendor_status="PENDING_VERIFICATION")
        event(vendor + "-verified", day, 20, "VENDOR_VERIFY", vendor=vendor,
              vendor_status="VERIFIED", transitions=["VERIFIED"])
        event(vendor + "-active", day, 40, "VENDOR_ACTIVATE", vendor=vendor,
              vendor_status="ACTIVE", transitions=["ACTIVE"])

    def purchase(prefix, vendor, day, minute, value, *, settles=False, needs_review=False):
        identifiers = {"vendor": vendor, "invoice": prefix + "-invoice", "payment": prefix + "-payment"}
        invoice_fields = {key: identifiers[key] for key in ("vendor", "invoice")}
        event(prefix + "-submitted", day, minute, "INVOICE_SUBMIT", **invoice_fields, invoice_status="EXTRACTED")
        event(prefix + "-validated", day, minute + 10, "INVOICE_VALIDATE", **invoice_fields,
              invoice_status="VALIDATED", transitions=["VALIDATED"], amount_minor=value, currency="INR")
        status = "PENDING_APPROVAL" if needs_review else "APPROVED"
        event(prefix + "-proposed", day, minute + 15, "PAYMENT_PROPOSE", **identifiers, status=status,
              transitions=[status], amount_minor=value, currency="INR", payment_version=1)
        if settles:
            payment = {**identifiers, "amount_minor": value, "currency": "INR", "payment_version": 1}
            event(prefix + "-scheduled", day, minute + 20, "PAYMENT_SCHEDULE_REQUEST", **payment,
                  status="SCHEDULED", transitions=["SCHEDULED"])
            attempt_id = key(prefix + "-attempt")
            event(prefix + "-claimed", day, minute + 25, "PAYMENT_CLAIM", **payment, status="EXECUTING",
                  transitions=["EXECUTING"], attempt_id=attempt_id)
            event(prefix + "-paid", day, minute + 30, "PAYMENT_SIMULATE", **payment, status="PAID",
                  transitions=["PAID"], attempt_id=attempt_id)
        return identifiers

    for vendor in ("established-mill", "established-tools", "suspended-foundry", "bank-change-supplier"):
        onboard(vendor, -90)
    for day in range(30):
        vendor = "established-mill" if day % 2 else "established-tools"
        purchase(f"normal-{day}", vendor, day, random.randint(60, 100), random.randint(1_000_000, 4_500_000), settles=True)
    event("suspension", 3, 40, "VENDOR_SUSPEND", vendor="suspended-foundry", actor=ADMIN,
          vendor_status="SUSPENDED", transitions=["SUSPENDED"])
    event("beneficiary-change", 7, 50, "VENDOR_BANK_CHANGE", vendor="bank-change-supplier", actor=ADMIN,
          vendor_status="PENDING_VERIFICATION", transitions=["PENDING_VERIFICATION"])
    purchase("bank-payment", "bank-change-supplier", 7, 110, 85_000_000, needs_review=True)
    onboard("rapid-vendor", 10)
    purchase("rapid", "rapid-vendor", 10, 100, 9_000_000, needs_review=True)
    for index in range(3):
        invoice = f"held-invoice-{index}"
        event(invoice, 14, index * 15, "INVOICE_SUBMIT", vendor="established-tools", invoice=invoice, invoice_status="EXTRACTED")
        event(invoice + "-hold", 14, index * 15 + 5, "INVOICE_VALIDATE", vendor="established-tools", invoice=invoice,
              decision="HOLD", invoice_status="HOLD" if index < 2 else "DISPUTED", failure_codes=["RECEIPT_REQUIRED"])
    repeat = purchase("repeat", "established-mill", 17, 200, 3_000_000, settles=True)
    event("duplicate-proposal", 17, 250, "PAYMENT_PROPOSE", **repeat, decision="REJECT", executed=False,
          amount_minor=3_000_000, currency="INR", failure_codes=["DUPLICATE_PAYMENT"])
    for index in range(5):
        vendor = "established-mill" if index % 2 else "established-tools"
        name = f"concentration-{index}"
        payment = purchase(name, vendor, 20 + index, 150, 85_000_000, needs_review=True)
        event(name + "-approval", 20 + index, 180, "PAYMENT_REVIEW", **payment,
              actor="finance-other" if index == 0 else "finance-dominant", status="APPROVED",
              transitions=["APPROVED"], approval_decision="APPROVE", reviewer_role="FINANCE_MANAGER",
              payment_version=1, amount_minor=85_000_000, currency="INR")
    event("identity-concern", 27, 40, "VENDOR_CREATE", vendor="identity-vendor", decision="REQUIRES_REVIEW",
          vendor_status="PENDING_REVIEW", case_id=key("synthetic-duplicate-case"),
          matches=[{"vendor_id": key("established-mill"), "signals": [{"kind": "address", "strength": "REVIEW"}]}])
    purchase("identity-activity", "identity-vendor", 28, 100, 4_000_000, needs_review=True)
    return rows


def seed_demo(db: Session, seed: int = 6, start: date = DEFAULT_START) -> tuple[str | None, int]:
    def add(model, **fields):
        db.execute(insert(model).values(**fields).on_conflict_do_nothing())

    add(Tenant, id=DEMO_TENANT, name="Apex Manufacturing · Synthetic Risk Demo")
    add(Role, tenant_id=DEMO_TENANT, name=COMPANY_ADMIN)
    admin_token = f"aw_user_{token_urlsafe(32)}"
    created = db.scalar(insert(User).values(tenant_id=DEMO_TENANT, id=ADMIN, token_hash=hash_token(admin_token))
                        .on_conflict_do_nothing().returning(User.id)) is not None
    add(UserRole, tenant_id=DEMO_TENANT, user_id=ADMIN, role_name=COMPANY_ADMIN)
    for reviewer in ("finance-dominant", "finance-other"):
        add(User, tenant_id=DEMO_TENANT, id=reviewer, token_hash=hash_token(token_urlsafe(32)))
    for kind in ("vendor", "invoice", "payment"):
        add(AgentIdentity, tenant_id=DEMO_TENANT, id=f"{kind}-agent-01", kind=kind,
            token_hash=hash_token(token_urlsafe(32)))

    rows = history(seed, start)
    audits, outbox = zip(*rows)
    db.execute(insert(AuditEvent).values(audits).on_conflict_do_nothing())
    queued = db.scalars(insert(OutboxEvent).values(outbox).on_conflict_do_nothing().returning(OutboxEvent.event_id)).all()
    return admin_token if created else None, len(queued)


def main() -> None:
    from pathlib import Path
    from scripts.private_tokens import write_new_tokens

    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=6)
    parser.add_argument("--start-date", type=date.fromisoformat, default=DEFAULT_START)
    parser.add_argument("--token-file", type=Path, default=Path(".env.analytics-tokens.json"))
    args = parser.parse_args()
    settings = Settings()
    if settings.app_env != "development":
        parser.error("The synthetic analytics tenant requires APP_ENV=development.")
    engine = make_engine(settings.database_url)
    written = False
    try:
        with sessionmaker(engine).begin() as db:
            token, count = seed_demo(db, args.seed, args.start_date)
            if token:
                write_new_tokens(args.token_file, {ADMIN: token})
                written = True
    except BaseException:
        if written:
            args.token_file.unlink(missing_ok=True)
        raise
    finally:
        engine.dispose()
    print(f"Queued {count} synthetic events in {DEMO_TENANT}.")
    if token:
        print("Development login saved to the requested private token file.")


if __name__ == "__main__":
    main()
