"""HTTP-only client for the independent Payment Agent."""

from uuid import UUID

from httpx2 import Client

from backend.app.schemas.payments import ExecutionRead, PaymentDecision, PaymentRead


class PaymentAgent:
    def __init__(self, client: Client, base_url: str, tenant_id: str, token: str):
        self.client = client
        self.payments_url = f"{base_url.rstrip('/')}/api/v1/tenants/{tenant_id}/payments"
        self.headers = {"Authorization": f"Bearer {token}"}

    def _decision(self, path: str = "", *, json=None, key: str | None = None) -> PaymentDecision:
        headers = self.headers if key is None else self.headers | {"Idempotency-Key": key}
        response = self.client.post(self.payments_url + path, headers=headers, json=json)
        body = response.json()
        if not isinstance(body, dict) or "decision" not in body:
            response.raise_for_status()
        return PaymentDecision.model_validate(body)

    def propose(self, invoice_id: UUID, *, request_id: str) -> PaymentDecision:
        return self._decision(json={"invoice_id": str(invoice_id)}, key=request_id)

    def schedule(self, payment_id: UUID) -> PaymentDecision:
        return self._decision(f"/{payment_id}/schedule")

    def status(self, payment_id: UUID) -> PaymentRead:
        response = self.client.get(f"{self.payments_url}/{payment_id}", headers=self.headers)
        response.raise_for_status()
        return PaymentRead.model_validate(response.json())

    def execution(self, payment_id: UUID) -> ExecutionRead:
        response = self.client.get(f"{self.payments_url}/{payment_id}/execution", headers=self.headers)
        response.raise_for_status()
        return ExecutionRead.model_validate(response.json())
