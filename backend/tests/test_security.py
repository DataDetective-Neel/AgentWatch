import logging

import pytest

from conftest import auth
from test_api import EVALUATE, PAYMENT, TENANT


@pytest.mark.parametrize("token", [None, "Basic private-marker", "Bearer aw_agent_private-marker"])
def test_authentication_failure_logs_only_a_server_trace(api, caplog, token):
    client, _, _ = api
    with caplog.at_level(logging.WARNING, logger="backend.app.core.security"):
        response = client.get(f"{TENANT}/company", headers={"Authorization": token} if token else {})

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    records = [record for record in caplog.records if record.name == "backend.app.core.security"]
    assert [record.getMessage() for record in records] == [
        f"event=authentication_failed trace_id={response.headers['X-Trace-ID']}",
    ]


def test_validation_does_not_echo_an_unrecognized_field_name(api):
    client, tokens, _ = api
    response = client.post(EVALUATE, json=PAYMENT | {"private-field-marker": "private-value-marker"},
                           headers=auth(tokens, "payment-agent-01"))
    assert response.status_code == 422
    assert response.json()["detail"] == [
        {"loc": ["body"], "msg": "Invalid request field", "type": "extra_forbidden"},
    ]
    assert "private-" not in response.text
