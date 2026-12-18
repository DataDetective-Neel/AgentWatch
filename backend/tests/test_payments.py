from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text

from conftest import race
from test_invoices import ROOT, call, invoice, order, procurement, submit, validate
from test_vendors import activate, attest, submit as submit_evidence

PAYMENTS = f"{ROOT}/payments"
AGENT = "payment-agent-01"
FINANCE = "finance-manager"
DEPT = "department-manager"
VERIFIER = "payment-bank-verifier"
ADMIN = "company-admin"


@pytest.fixture
def payments(procurement):
    api, _, path, _, _ = procurement
    from scripts.seed import seed_payment_roles

    with api[2].begin() as db:
        api[1].update(seed_payment_roles(db))
    # Procurement's original bank attestation belongs to Finance. Rotate it
    # through the public workflow to use an independent verifier for payments.
    rotate_bank(api, path)
    return procurement


def rotate_bank(api, path):
    call(api, "POST", path + "/bank-change", {"reason": "Replace supplier bank evidence"}, actor=ADMIN)
    attest(api, path, submit_evidence(api, path, "BANK"), bank_ref=f"bank_{uuid4().hex}", actor=VERIFIER)
    assert activate(api, path)["vendor_status"] == "ACTIVE"


def prepare(setup, amount=3_000_000, *, future=False, category="materials", accepted=True, validate_now=True,
            number="INV-001"):
    api, _, _, now, template = setup
    terms = 30 if future else 0
    order(setup, accepted=1 if accepted else None, category=category, payment_terms_days=terms,
          authorized_amount_minor=amount, lines=[template["lines"][0] | {
              "quantity_ordered": "1", "unit_price_minor": amount, "tax_amount_minor": 0, "line_total_minor": amount,
          }])
    invoice_date = now.date()
    row = submit(api, invoice(setup, number=number, quantity=1, subtotal_minor=amount, tax_minor=0, total_amount_minor=amount,
                              due_date=(invoice_date + timedelta(days=terms)).isoformat(), lines=[{
                                  "po_line_number": 1, "description": "Castings", "quantity": "1",
                                  "unit_price_minor": amount, "tax_minor": 0, "line_total_minor": amount,
                              }]))
    if validate_now:
        validation = validate(api, row["invoice_id"])
        assert validation["invoice_status"] == ("VALIDATED" if accepted else "HOLD"), validation
    return row["invoice_id"]


def propose_payment(api, invoice_id, *, key=None, expected=201, actor=AGENT):
    return call(api, "POST", PAYMENTS, {"invoice_id": invoice_id}, actor=actor, key=key, expected=expected)


def review(api, payment, actor, *, expected=200, decision="APPROVE", **fields):
    return call(api, "POST", f"{PAYMENTS}/{payment['payment_id']}/approval", fields | {
        "payment_version": payment["payment_version"], "decision": decision, "reason": "Reviewed payment evidence",
    }, actor=actor, expected=expected)


def schedule(api, payment, *, actor=AGENT, expected=200):
    return call(api, "POST", f"{PAYMENTS}/{payment['payment_id']}/schedule", actor=actor, expected=expected)


def payment_status(api, payment):
    return call(api, "GET", f"{PAYMENTS}/{payment['payment_id']}", actor=AGENT)["status"]


def poll(api, outcome="SUCCESS", **options):
    from backend.app.services.payment_worker import poll_payments

    return poll_payments(api[2], outcome, **options)


def test_payment_proposal_requires_authentication(api):
    assert api[0].post(PAYMENTS, json={"invoice_id": str(uuid4())}).status_code == 401


@pytest.mark.parametrize(("amount", "roles"), [
    (3_000_000, []), (5_000_000, []), (5_000_001, ["DEPARTMENT_MANAGER"]),
    (10_000_000, ["DEPARTMENT_MANAGER"]), (50_000_000, ["DEPARTMENT_MANAGER"]),
    (50_000_001, ["FINANCE_MANAGER"]), (85_000_000, ["FINANCE_MANAGER"]),
    (200_000_000, ["FINANCE_MANAGER"]), (200_000_001, ["FINANCE_MANAGER", "CFO"]),
    (250_000_000, ["FINANCE_MANAGER", "CFO"]),
])
def test_payment_thresholds(payments, amount, roles):
    api = payments[0]
    result = propose_payment(api, prepare(payments, amount))
    assert result["status"] == ("PENDING_APPROVAL" if roles else "APPROVED")
    assert result["missing_roles"] == roles


def test_proposal_requires_valid_invoice_and_is_idempotent(payments):
    api = payments[0]
    invoice_id = prepare(payments, validate_now=False)
    assert propose_payment(api, invoice_id, expected=409)["decision"] == "REJECT"
    assert validate(api, invoice_id)["invoice_status"] == "VALIDATED"
    first = propose_payment(api, invoice_id, key="proposal")
    assert propose_payment(api, invoice_id, key="proposal") == first
    assert "DUPLICATE_PAYMENT" in propose_payment(api, invoice_id, expected=409)["reason"]


def test_both_roles_must_be_filled_by_distinct_reviewers(payments):
    api = payments[0]
    with api[2].begin() as db:
        db.execute(text("INSERT INTO user_roles VALUES ('apex-manufacturing', 'finance-manager', 'CFO')"))
    payment = propose_payment(api, prepare(payments, 250_000_000))
    assert schedule(api, payment)["status"] == "PENDING_APPROVAL"
    assert review(api, payment, FINANCE)["missing_roles"] == ["CFO"]
    review(api, payment, FINANCE, expected=409)
    assert schedule(api, payment)["status"] == "PENDING_APPROVAL"
    assert review(api, payment, "cfo")["status"] == "APPROVED"
    assert schedule(api, payment)["status"] == "SCHEDULED"


def test_approval_authentication_and_department_scope(payments):
    api = payments[0]
    payment = propose_payment(api, prepare(payments, 10_000_000, category="facilities"))
    review(api, payment, AGENT, expected=403)
    review(api, payment, DEPT, expected=403)
    review(api, payment, FINANCE, expected=403)
    path = f"{PAYMENTS}/{payment['payment_id']}/approval"
    assert api[0].post(path, json={"decision": "APPROVE"}).status_code == 401
    call(api, "GET", f"{PAYMENTS}/{payment['payment_id']}/approval-requirements", actor=DEPT, expected=404)


def test_reviewer_can_inspect_current_evidence_and_reject(payments):
    api = payments[0]
    payment = propose_payment(api, prepare(payments, 10_000_000))
    tasks = call(api, "GET", f"{ROOT}/payment-approval-tasks", actor=DEPT)
    assert tasks[0]["payment"]["payment_id"] == payment["payment_id"]
    assert tasks[0]["caller_approval_roles"] == ["DEPARTMENT_MANAGER"]
    assert tasks[0]["invoice_validation_id"] and tasks[0]["purchase_order_id"] and tasks[0]["bank_evidence_id"]
    assert tasks[0]["invoice_status"] == "VALIDATED" and tasks[0]["vendor_status"] == "ACTIVE"
    assert tasks[0]["evidence_refs"] and not tasks[0]["execution_authorized"]
    review(api, payment, DEPT, expected=403, approval_for="CFO")
    assert review(api, payment, DEPT, decision="REJECT")["status"] == "REJECTED"
    details = call(api, "GET", f"{PAYMENTS}/{payment['payment_id']}/approval-requirements", actor=DEPT)
    assert details["approvals"][0]["decision"] == "REJECT"
    assert details["approvals"][0]["currency"] == "INR"
    assert details["approvals"][0]["account_ref_id"] == payment["account_ref_id"]
    schedule(api, payment, expected=409)


def test_bank_verifier_cannot_authorize_own_beneficiary(procurement):
    api = procurement[0]
    payment = propose_payment(api, prepare(procurement, 85_000_000))
    review(api, payment, FINANCE, expected=403)
    assert payment_status(api, payment) == "PENDING_APPROVAL"


def test_bank_rotation_invalidates_approvals(payments):
    api, _, path, _, _ = payments
    invoice_id = prepare(payments, 85_000_000)
    payment = propose_payment(api, invoice_id)
    assert review(api, payment, FINANCE)["status"] == "APPROVED"
    schedule(api, payment)
    rotate_bank(api, path)
    poll(api)
    assert payment_status(api, payment) == "HOLD"
    assert validate(api, invoice_id)["invoice_status"] == "VALIDATED"
    refreshed = schedule(api, payment)
    assert refreshed["status"] == "PENDING_APPROVAL"
    assert refreshed["bank_account_version"] > payment["bank_account_version"]
    assert refreshed["payment_version"] > payment["payment_version"]
    assert review(api, payment, FINANCE, expected=409)["decision"] == "REJECT"
    assert review(api, refreshed, FINANCE)["status"] == "APPROVED"


@pytest.mark.reliability
def test_future_payment_survives_a_worker_restart(payments):
    api = payments[0]
    payment = propose_payment(api, prepare(payments, future=True))
    schedule(api, payment)
    poll(api)
    poll(api)
    assert payment_status(api, payment) == "SCHEDULED"
    assert call(api, "GET", f"{PAYMENTS}/{payment['payment_id']}/attempts", actor=AGENT) == []
    execution = call(api, "GET", f"{PAYMENTS}/{payment['payment_id']}/execution", actor=AGENT)
    due_at = datetime.fromisoformat(execution["schedule"]["scheduled_for"])
    assert (due_at.astimezone(UTC).hour, due_at.minute) == (18, 30)


@pytest.mark.reliability
def test_concurrent_jobs_have_one_durable_operation(payments):
    api = payments[0]
    payment = propose_payment(api, prepare(payments))
    schedule(api, payment)
    assert all(race(lambda _: poll(api), *range(20)))
    poll(api)
    assert payment_status(api, payment) == "PAID"
    attempts = call(api, "GET", f"{PAYMENTS}/{payment['payment_id']}/attempts", actor=AGENT)
    assert len(attempts) == 1 and attempts[0]["status"] == "SUCCESS"
    with api[2]() as db:
        assert db.scalar(text("SELECT count(*) FROM simulated_payment_operations")) == 1


def test_worker_audit_distinguishes_executor_from_proposing_agent(payments):
    from backend.app.services.analytics_delivery import poll_analytics

    api = payments[0]
    payment = propose_payment(api, prepare(payments))
    schedule(api, payment)
    assert poll(api)
    assert poll_analytics(api[2])
    events = call(api, "GET", f"{ROOT}/audit/events?action=PAYMENT_SIMULATE&actor=payment-worker", actor=ADMIN)
    assert len(events["items"]) == 1
    event = events["items"][0]
    assert event["actor_id"] == "payment-worker" and event["agent_id"] == AGENT
    with api[2]() as db:
        outbox, projection = db.execute(text("""
            SELECT o.payload, p.payload FROM outbox_events o
            JOIN analytics_events p ON p.tenant_id = o.tenant_id AND p.event_id = o.event_id
            WHERE o.event_id = :id
        """), {"id": event["id"]}).one()
    assert outbox["system_actor"] == "payment-worker"
    assert projection["actor_type"] == "SYSTEM" and projection["actor_id"] == "payment-worker"
    assert projection["agent_id"] == AGENT


@pytest.mark.reliability
def test_concurrent_proposals_cannot_reserve_the_same_invoice(payments):
    api = payments[0]
    invoice_id = prepare(payments)
    client, tokens, _ = api

    def propose(key):
        return client.post(PAYMENTS, json={"invoice_id": invoice_id},
                           headers={"Authorization": f"Bearer {tokens[AGENT]}", "Idempotency-Key": key})

    responses = race(propose, "different-key-one", "different-key-two")
    assert sorted(response.status_code for response in responses) == [201, 409]


def test_stale_validation_after_scheduling_cannot_pay(payments):
    api = payments[0]
    payment = propose_payment(api, prepare(payments))
    schedule(api, payment)
    with api[2].begin() as db:
        db.execute(text("UPDATE purchase_orders SET status = 'CLOSED'"))
    poll(api)
    assert payment_status(api, payment) == "HOLD"
    with api[2]() as db:
        assert db.scalar(text("SELECT count(*) FROM simulated_payment_operations")) == 0


def test_new_policy_requires_fresh_human_approval(payments):
    from backend.app.schemas.policies import DraftPolicy
    from backend.app.services.policies import active_version, activate_version, create_draft

    api = payments[0]
    payment = propose_payment(api, prepare(payments, 85_000_000))
    review(api, payment, FINANCE)
    schedule(api, payment)
    with api[2].begin() as db:
        policy = active_version(db, "apex-manufacturing", "payment")
        draft = create_draft(db, "apex-manufacturing", "payment",
                             DraftPolicy(configuration=policy.configuration), ADMIN, uuid4().hex)
        activate_version(db, "apex-manufacturing", "payment", draft.version, ADMIN, uuid4().hex)
    poll(api)
    path = f"{PAYMENTS}/{payment['payment_id']}/approval-requirements"
    details = call(api, "GET", path, actor=FINANCE)
    assert details["payment"]["status"] == "PENDING_APPROVAL"
    assert not details["approvals"][0]["valid"]
    assert details["missing_roles"] == ["FINANCE_MANAGER"]
    assert details["payment"]["policy_version_id"] != payment["bound_policy_version_id"]


def test_pre_execution_revalidates_after_claim_commit(payments):
    from backend.app.core.security import Identity
    from backend.app.services.gateway import Gateway, Operation
    from backend.app.services.payment_worker import PAYMENT_WORKER
    from backend.app.services.payments import run_payment_action

    api = payments[0]
    payment = propose_payment(api, prepare(payments, 10_000_000))
    review(api, payment, DEPT)
    schedule(api, payment)
    tenant = "apex-manufacturing"
    with api[2]() as db:
        caller = Identity(tenant, "payment-worker", "system", frozenset())
        _, claim = run_payment_action(
            Gateway(db, caller, tenant, uuid4().hex), Operation("payment", "PAYMENT_CLAIM", PAYMENT_WORKER),
            lambda workflow: workflow.claim(), payment_id=UUID(payment["payment_id"]),
        )
    assert claim.status == "EXECUTING"
    with api[2].begin() as db:
        db.execute(text("DELETE FROM payment_department_scopes"))
    poll(api)
    assert payment_status(api, payment) == "PENDING_APPROVAL"
    with api[2]() as db:
        assert db.scalar(text("SELECT status FROM payment_attempts")) == "BLOCKED"
        assert db.scalar(text("SELECT count(*) FROM simulated_payment_operations")) == 0


@pytest.mark.reliability
@pytest.mark.parametrize("event_type", ["PAYMENT_PROPOSE", "PAYMENT_CLAIM", "PAYMENT_SIMULATE"])
def test_outbox_rollback_and_worker_recovery(payments, event_type):
    api = payments[0]
    invoice_id = prepare(payments)
    if event_type != "PAYMENT_PROPOSE":
        payment = propose_payment(api, invoice_id)
        schedule(api, payment)
    with api[2].begin() as db:
        db.execute(text(f"""
            CREATE FUNCTION block_payment_outbox() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.event_type = '{event_type}' THEN
                    RAISE EXCEPTION 'Blocking the payment outbox insert';
                END IF;
                RETURN NEW;
            END
            $$
        """))
        db.execute(text("CREATE TRIGGER reject_payment_outbox BEFORE INSERT ON outbox_events "
                        "FOR EACH ROW EXECUTE FUNCTION block_payment_outbox()"))

    if event_type == "PAYMENT_PROPOSE":
        propose_payment(api, invoice_id, key="retry-proposal", expected=503)
    else:
        assert not poll(api)
        expected = "SCHEDULED" if event_type == "PAYMENT_CLAIM" else "EXECUTING"
        assert payment_status(api, payment) == expected

    with api[2].begin() as db:
        assert db.scalar(text("SELECT count(*) FROM audit_events WHERE action = :action"), {"action": event_type}) == 0
        assert db.scalar(text("SELECT count(*) FROM payment_attempts")) == (event_type == "PAYMENT_SIMULATE")
        assert db.scalar(text("SELECT count(*) FROM simulated_payment_operations")) == 0
        db.execute(text("DROP TRIGGER reject_payment_outbox ON outbox_events"))

    if event_type == "PAYMENT_PROPOSE":
        payment = propose_payment(api, invoice_id, key="retry-proposal")
        schedule(api, payment)
    assert poll(api)
    assert payment_status(api, payment) == "PAID"
    with api[2]() as db:
        rows = db.execute(text("""
            SELECT a.action, a.agent_id, a.trace_id, o.payload FROM audit_events a
            JOIN outbox_events o ON o.event_id = a.id WHERE a.action LIKE 'PAYMENT_%'
        """)).all()
        assert {row.action for row in rows} == {
            "PAYMENT_PROPOSE", "PAYMENT_SCHEDULE_REQUEST", "PAYMENT_CLAIM", "PAYMENT_SIMULATE",
        }
        for action, agent, trace, event in rows:
            assert event["invoice_id"] == invoice_id and event["payment_id"] == payment["payment_id"]
            assert event["trace_id"] == trace and event["tenant_id"] == "apex-manufacturing"
            assert agent == AGENT and event["bank_account_version"] == payment["bank_account_version"]
            if action in ("PAYMENT_CLAIM", "PAYMENT_SIMULATE"):
                assert event["operation_key"] == payment["payment_id"]


def test_tenant_isolation_and_no_agent_execution_endpoint(payments):
    from backend.app.core.security import hash_token
    from backend.app.models import AgentIdentity, Tenant

    api = payments[0]
    payment = propose_payment(api, prepare(payments))
    token = f"aw_agent_{uuid4().hex}"
    with api[2].begin() as db:
        db.add(Tenant(id="other-company", name="Other Company"))
        db.flush()
        db.add(AgentIdentity(tenant_id="other-company", id=AGENT, kind="payment", token_hash=hash_token(token)))
    path = f"{PAYMENTS}/{payment['payment_id']}"
    client, tokens, _ = api
    other = {"Authorization": f"Bearer {token}", "Idempotency-Key": "cross-tenant"}
    assert client.get(path, headers=other).status_code == 403
    assert client.post(path + "/schedule", headers=other).status_code == 403
    assert client.post(PAYMENTS, headers=other, json={"invoice_id": payment["invoice_id"]}).status_code == 403
    assert client.get(path.replace("apex-manufacturing", "other-company"), headers=other).status_code == 404
    agent = {"Authorization": f"Bearer {tokens[AGENT]}", "Idempotency-Key": "forge"}
    assert client.post(path + "/execute", headers=agent, json={"status": "PAID"}).status_code == 404
    assert client.post(PAYMENTS, headers=agent, json={"invoice_id": payment["invoice_id"],
                                                    "status": "PAID"}).status_code == 422
    assert payment_status(api, payment) == "APPROVED"


def test_cancel_closes_scheduled_work(payments):
    api = payments[0]
    payment = propose_payment(api, prepare(payments))
    path = f"{PAYMENTS}/{payment['payment_id']}/cancellation"
    schedule(api, payment)
    call(api, "POST", path, {"reason": "Payment withdrawn"}, actor=AGENT, expected=403)
    assert call(api, "POST", path, {"reason": "Payment withdrawn"}, actor=ADMIN)["status"] == "CANCELLED"
    poll(api)
    assert payment_status(api, payment) == "CANCELLED"


def test_definitive_failure_is_terminal(payments):
    api = payments[0]
    payment = propose_payment(api, prepare(payments))
    schedule(api, payment)
    poll(api, "DEFINITIVE_FAILURE")
    poll(api)
    assert payment_status(api, payment) == "FAILED"
    schedule(api, payment, expected=409)


def test_simulator_reuses_its_durable_outcome(payments):
    from sqlalchemy import select

    from backend.app.models.payments import PaymentAttempt, SimulatedPaymentOperation
    from backend.app.services.payment_executor import simulate_payment
    from backend.app.services.policies import lock_tenant

    api = payments[0]
    payment = propose_payment(api, prepare(payments))
    schedule(api, payment)
    poll(api)
    with api[2].begin() as db:
        lock_tenant(db, "apex-manufacturing")
        attempt = db.scalar(select(PaymentAttempt))
        replay = simulate_payment(db, attempt, "DEFINITIVE_FAILURE", datetime.now(UTC))
        assert replay.outcome == "SUCCESS"
        assert replay.executor_reference == attempt.executor_reference
        assert len(list(db.scalars(select(SimulatedPaymentOperation)))) == 1


@pytest.mark.parametrize(("confirmation", "status"), [("SUCCESS", "PAID"), ("DEFINITIVE_FAILURE", "FAILED")])
def test_unknown_requires_authorized_lookup(payments, confirmation, status):
    api = payments[0]
    payment = propose_payment(api, prepare(payments))
    schedule(api, payment)
    poll(api, "UNKNOWN", unknown_confirmation=confirmation)
    poll(api)
    assert payment_status(api, payment) == "RECONCILIATION_REQUIRED"
    path = f"{PAYMENTS}/{payment['payment_id']}/reconciliation"
    body = {"reason": "Check the simulator operation"}
    call(api, "POST", path, body, actor=AGENT, expected=403)
    assert call(api, "POST", path, body, actor=FINANCE)["status"] == "RECONCILIATION_REQUIRED"
    with api[2].begin() as db:
        db.execute(text("UPDATE simulated_payment_operations SET confirmation_at = clock_timestamp()"))
    assert call(api, "POST", path, body, actor=FINANCE)["status"] == status
    assert call(api, "GET", path, actor=FINANCE)["observed_executor_status"] == confirmation
    with api[2]() as db:
        assert db.scalar(text("SELECT count(*) FROM simulated_payment_operations")) == 1


def test_unresolved_simulation_is_never_retried_or_human_overridden(payments):
    api = payments[0]
    payment = propose_payment(api, prepare(payments))
    schedule(api, payment)
    poll(api, "UNKNOWN", unknown_confirmation="UNKNOWN")
    for _ in range(2):
        assert poll(api)
        path = f"{PAYMENTS}/{payment['payment_id']}/reconciliation"
        result = call(api, "POST", path, {"reason": "Still waiting for evidence"}, actor=ADMIN)
        assert result["status"] == "RECONCILIATION_REQUIRED"
    with api[2]() as db:
        assert db.scalar(text("SELECT count(*) FROM simulated_payment_operations")) == 1
