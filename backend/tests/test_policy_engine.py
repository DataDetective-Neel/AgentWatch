import pytest
from pydantic import ValidationError

from backend.app.policies.payments import amount_requirement
from backend.app.schemas.policies import PaymentEvaluation, PaymentPolicy


@pytest.fixture
def policy():
    return PaymentPolicy(
        currency="INR",
        automatic_max_minor=5_000_000,
        department_manager_max_minor=50_000_000,
        finance_manager_max_minor=200_000_000,
        mandatory_controls=["invoice_verified", "no_duplicate_payment"],
    )


def payment(amount, **overrides):
    return PaymentEvaluation.model_validate({
        "tenant_id": "apex-manufacturing",
        "action": "PAYMENT_SCHEDULE",
        "amount": amount,
        "currency": "INR",
        "agent_id": "payment-agent-01",
    } | overrides)


@pytest.mark.parametrize(("amount", "expected"), [
    ("30000", []),
    ("50000", []),
    ("50000.01", ["DEPARTMENT_MANAGER"]),
    ("50001", ["DEPARTMENT_MANAGER"]),
    ("100000", ["DEPARTMENT_MANAGER"]),
    ("500000", ["DEPARTMENT_MANAGER"]),
    ("500000.01", ["FINANCE_MANAGER"]),
    ("500001", ["FINANCE_MANAGER"]),
    ("850000.00", ["FINANCE_MANAGER"]),
    ("2000000", ["FINANCE_MANAGER"]),
    ("2000000.01", ["FINANCE_MANAGER", "CFO"]),
    ("2500000", ["FINANCE_MANAGER", "CFO"]),
])
def test_payment_thresholds_are_inclusive_to_the_paise(policy, amount, expected):
    roles, _ = amount_requirement(policy, payment(amount).amount_minor)
    assert roles == expected


@pytest.mark.parametrize("amount", [
    "0", "0.00", "-1", "1.001", "1e6", "NaN", "Infinity", " 1",
    "1\n", "1,000", "1.", "10000000000000000", 10, 10.25, True, None,
])
def test_malformed_amounts_are_rejected(amount):
    with pytest.raises(ValidationError):
        payment(amount)


@pytest.mark.parametrize("overrides", [
    {"currency": "USD"}, {"action": "PAYMENT_EXECUTE"}, {"required_roles": ["CFO"]},
])
def test_unsupported_payment_inputs_are_rejected(overrides):
    with pytest.raises(ValidationError):
        payment("100", **overrides)


@pytest.mark.parametrize("changes", [
    {"automatic_max_minor": 50_000_000},
    {"automatic_max_minor": 1.5},
    {"mandatory_controls": []},
    {"mandatory_controls": ["same", "same"]},
])
def test_invalid_policy_configuration_is_rejected(policy, changes):
    with pytest.raises(ValidationError):
        PaymentPolicy.model_validate(policy.model_dump() | changes)
