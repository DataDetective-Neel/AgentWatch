import json
import re
from collections.abc import Sequence
from datetime import UTC
from time import monotonic, sleep
from uuid import UUID, uuid4

import httpx2

from backend.app.core.analytics_config import SnowflakeConfig
from backend.app.models.analytics import AnalyticsEventRecord

_STATEMENTS = "/api/v2/statements"
_STATEMENT_TIMEOUT = 30
_CONFIRMATION_TIMEOUT = 35
_HTTP_TIMEOUT = 10
_POLL_INTERVAL = 0.5

_MERGE = """
MERGE INTO RAW_AGENT_EVENTS AS target
USING (
    SELECT row_data.value:tenant_id::VARCHAR AS tenant_id,
           row_data.value:event_id::VARCHAR AS event_id,
           row_data.value:schema_version::NUMBER(5, 0) AS schema_version,
           TO_TIMESTAMP_TZ(row_data.value:event_timestamp::VARCHAR, 'AUTO') AS event_timestamp,
           TO_TIMESTAMP_TZ(row_data.value:received_at::VARCHAR, 'AUTO') AS received_at,
           row_data.value:payload AS raw_payload,
           row_data.value:payload_hash::VARCHAR AS payload_hash
    FROM TABLE(FLATTEN(INPUT => PARSE_JSON(?))) AS row_data
    QUALIFY ROW_NUMBER() OVER (PARTITION BY tenant_id, event_id ORDER BY received_at, payload_hash) = 1
) AS source
ON target.tenant_id = source.tenant_id AND target.event_id = source.event_id
WHEN NOT MATCHED THEN INSERT (
    tenant_id, event_id, schema_version, event_timestamp, received_at, raw_payload, payload_hash
) VALUES (
    source.tenant_id, source.event_id, source.schema_version, source.event_timestamp,
    source.received_at, source.raw_payload, source.payload_hash
)
"""


class SnowflakeDeliveryError(RuntimeError):
    def __init__(self, code: str, *, retryable: bool = True, outcome_unknown: bool = False):
        super().__init__(code)
        self.code = code
        self.retryable = retryable
        self.outcome_unknown = outcome_unknown


class SnowflakeSink:
    def __init__(self, config: SnowflakeConfig, *, transport: httpx2.BaseTransport | None = None):
        self.config = config
        self._transport = transport

    def deliver(self, records: Sequence[AnalyticsEventRecord]) -> None:
        if not records:
            return
        rows = [
            {
                "tenant_id": record.tenant_id,
                "event_id": str(record.event_id),
                "schema_version": record.schema_version,
                "event_timestamp": record.event_timestamp.astimezone(UTC).isoformat(),
                "received_at": record.received_at.astimezone(UTC).isoformat(),
                "payload": record.payload,
                "payload_hash": record.payload_hash,
            }
            for record in records
        ]
        self._execute(_MERGE, {"1": {"type": "TEXT", "value": json.dumps(rows, allow_nan=False)}})

    def verify_connection(self) -> None:
        result = self._execute(
            "SELECT CURRENT_USER(), CURRENT_ROLE(), (SELECT COUNT(*) FROM RAW_AGENT_EVENTS WHERE FALSE)"
        )
        if result.get("data") != [[self.config.user, self.config.role, "0"]]:
            raise SnowflakeDeliveryError("SNOWFLAKE_IDENTITY_MISMATCH", retryable=False)

    def _execute(self, statement: str, bindings: dict | None = None) -> dict:
        request = {
            "statement": statement,
            "timeout": _STATEMENT_TIMEOUT,
            "warehouse": self.config.warehouse,
            "database": self.config.database,
            "schema": self.config.schema,
            "role": self.config.role,
        }
        if bindings is not None:
            request["bindings"] = bindings

        deadline = monotonic() + _CONFIRMATION_TIMEOUT
        try:
            with httpx2.Client(
                base_url=f"https://{self.config.account.lower()}.snowflakecomputing.com",
                headers={
                    "Authorization": f"Bearer {self.config.token.get_secret_value()}",
                    "X-Snowflake-Authorization-Token-Type": "PROGRAMMATIC_ACCESS_TOKEN",
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                    "User-Agent": "AgentWatch/1.0",
                },
                timeout=_HTTP_TIMEOUT,
                follow_redirects=False,
                trust_env=False,
                transport=self._transport,
            ) as client:
                response = client.post(
                    _STATEMENTS, params={"async": "true", "requestId": str(uuid4())}, json=request
                )
                handle = None
                while True:
                    body = _response_body(response)
                    status = response.status_code
                    if status == 200:
                        if body.get("code") == "090001" and body.get("sqlState") == "00000":
                            return body
                        raise SnowflakeDeliveryError("SNOWFLAKE_INVALID_RESULT", outcome_unknown=True)
                    if status == 202:
                        next_handle = _statement_handle(body)
                        if handle is not None and next_handle != handle:
                            raise SnowflakeDeliveryError("SNOWFLAKE_INVALID_HANDLE", outcome_unknown=True)
                        handle = next_handle
                    elif status != 429 or not handle:
                        raise _response_error(status, body)

                    remaining = deadline - monotonic()
                    if remaining <= _POLL_INTERVAL:
                        raise SnowflakeDeliveryError("SNOWFLAKE_CONFIRMATION_TIMEOUT", outcome_unknown=True)
                    sleep(_POLL_INTERVAL)
                    response = client.get(
                        f"{_STATEMENTS}/{handle}", timeout=min(_HTTP_TIMEOUT, remaining - _POLL_INTERVAL)
                    )
        except httpx2.RequestError:
            raise SnowflakeDeliveryError("SNOWFLAKE_TRANSPORT", outcome_unknown=True) from None


def _response_body(response: httpx2.Response) -> dict:
    try:
        value = response.json()
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _statement_handle(body: dict) -> UUID:
    try:
        return UUID(body["statementHandle"])
    except (KeyError, TypeError, ValueError, AttributeError):
        raise SnowflakeDeliveryError("SNOWFLAKE_INVALID_HANDLE", outcome_unknown=True) from None


def _response_error(status: int, body: dict) -> SnowflakeDeliveryError:
    code = body.get("code")
    safe_code = f"_{code}" if isinstance(code, str) and re.fullmatch(r"[0-9]{6}", code) else ""
    return SnowflakeDeliveryError(
        f"SNOWFLAKE_HTTP_{status}{safe_code}",
        retryable=status in {408, 429} or status >= 500,
        outcome_unknown=status >= 500,
    )
