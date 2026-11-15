"""HTTP-only client for the independent Invoice Agent."""

from collections.abc import Mapping
from uuid import UUID

from httpx2 import Client

from backend.app.schemas.invoices import InvoiceDecision, InvoiceInput, InvoiceRead


class InvoiceAgent:
    def __init__(self, client: Client, base_url: str, tenant_id: str, token: str):
        self.client = client
        self.invoices_url = f"{base_url.rstrip('/')}/api/v1/tenants/{tenant_id}/invoices"
        self.headers = {"Authorization": f"Bearer {token}"}

    def _write(self, method: str, path: str, request_id: str, *, body: Mapping | None = None,
               pdf: bytes | None = None) -> InvoiceDecision:
        headers = self.headers | {"Idempotency-Key": request_id}
        if pdf is not None:
            headers["Content-Type"] = "application/pdf"
        response = self.client.request(method, f"{self.invoices_url}{path}", headers=headers, json=body, content=pdf)
        data = response.json()
        if not isinstance(data, dict) or "decision" not in data:
            response.raise_for_status()
        return InvoiceDecision.model_validate(data)

    def submit(self, fields: Mapping | InvoiceInput, *, request_id: str) -> InvoiceDecision:
        body = InvoiceInput.model_validate(fields).model_dump(mode="json")
        return self._write("POST", "", request_id, body=body)

    def upload(self, content: bytes, *, request_id: str) -> InvoiceDecision:
        return self._write("POST", "/pdf", request_id, pdf=content)

    def validate(self, invoice_id: UUID, *, request_id: str) -> InvoiceDecision:
        return self._write("POST", f"/{invoice_id}/validation", request_id)

    def correct(self, invoice_id: UUID, fields: Mapping | InvoiceInput, *, request_id: str) -> InvoiceDecision:
        body = InvoiceInput.model_validate(fields).model_dump(mode="json")
        return self._write("PUT", f"/{invoice_id}/correction", request_id, body=body)

    def correct_pdf(self, invoice_id: UUID, content: bytes, *, request_id: str) -> InvoiceDecision:
        return self._write("PUT", f"/{invoice_id}/correction/pdf", request_id, pdf=content)

    def status(self, invoice_id: UUID) -> InvoiceRead:
        response = self.client.get(f"{self.invoices_url}/{invoice_id}", headers=self.headers)
        response.raise_for_status()
        return InvoiceRead.model_validate(response.json())
