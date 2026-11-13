from backend.app.schemas.policies import ApprovalRole, PaymentPolicy


def format_rupees(amount_minor: int) -> str:
    rupees, paise = divmod(amount_minor, 100)
    return f"{rupees}.{paise:02d}" if paise else str(rupees)


def amount_requirement(policy: PaymentPolicy, amount_minor: int) -> tuple[list[ApprovalRole], str]:
    if amount_minor <= policy.automatic_max_minor:
        return [], f"Payment is at or below INR {format_rupees(policy.automatic_max_minor)}"

    if amount_minor <= policy.department_manager_max_minor:
        return ["DEPARTMENT_MANAGER"], f"Payment exceeds INR {format_rupees(policy.automatic_max_minor)}"

    if amount_minor <= policy.finance_manager_max_minor:
        return ["FINANCE_MANAGER"], f"Payment exceeds INR {format_rupees(policy.department_manager_max_minor)}"

    return ["FINANCE_MANAGER", "CFO"], f"Payment exceeds INR {format_rupees(policy.finance_manager_max_minor)}"
