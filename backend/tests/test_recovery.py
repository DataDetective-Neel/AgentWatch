"""Opt-in restore drill; all source data and the target database are disposable."""

import hashlib
import json
import os
import subprocess
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from backend.app.core.config import Settings
from backend.app.main import create_app
from backend.app.models import Base
from backend.app.services.analytics_delivery import poll_analytics
from backend.app.services.payment_worker import poll_payments
from scripts.demo_payments import run_console_demo
from scripts.seed import seed_apex, seed_invoice_policy, seed_payment_roles, seed_vendor_policy


def snapshot(engine):
    """Compare every row, including approvals, audit and durable worker state."""
    with engine.connect() as db:
        return {
            name: hashlib.sha256(json.dumps(sorted(
                db.scalars(text(f'SELECT row_to_json(t)::text FROM "{name}" t')).all(),
            )).encode()).hexdigest()
            for name in [*sorted(Base.metadata.tables), "alembic_version"]
        }


@pytest.mark.recovery
def test_backup_restore_preserves_workflow_and_restarts_workers(database):
    container = os.environ.get("AW_RECOVERY_CONTAINER")
    if not container:
        pytest.skip("Set AW_RECOVERY_CONTAINER to the local PostgreSQL Docker container ID")
    url, sessions = database
    source_url = make_url(url)
    schema = source_url.query["options"].split("=", 1)[1]
    target = "recovery_" + uuid4().hex
    archive = "/tmp/" + target + ".dump"

    def pg(*args):
        result = subprocess.run(["docker", "exec", container, *args], capture_output=True)
        # Never surface raw command errors or captured connection details.
        if result.returncode:
            pytest.fail("Recovery PostgreSQL command failed: " + args[0], pytrace=False)

    with sessions.begin() as db:
        tokens = seed_apex(db)
        seed_vendor_policy(db)
        seed_invoice_policy(db)
        tokens.update(seed_payment_roles(db))
    with TestClient(create_app(Settings(database_url=url, app_env="development"))) as client:
        records = run_console_demo(client, "http://testserver", sessions, {
            name: tokens[identity] for name, identity in {
                "admin": "company-admin", "finance": "finance-manager", "bank": "payment-bank-verifier",
                "vendor": "vendor-agent-01", "invoice": "invoice-agent-01", "payment": "payment-agent-01",
            }.items()
        })
    source_engine = sessions.kw["bind"]
    expected = snapshot(source_engine)
    control = create_engine(source_url, isolation_level="AUTOCOMMIT", hide_parameters=True)
    restored = None
    created = False
    try:
        with control.connect() as db:
            db.execute(text(f'CREATE DATABASE "{target}"'))
            created = True
        pg("pg_dump", "-U", source_url.username, "-d", source_url.database,
           "--schema", schema, "--format=custom", "--no-owner", "--no-acl", "--file", archive)
        pg("pg_restore", "-U", source_url.username, "-d", target,
           "--no-owner", "--no-acl", "--exit-on-error", archive)
        restored = create_engine(source_url.set(database=target), hide_parameters=True)
        assert snapshot(restored) == expected
        restarted = sessionmaker(restored)
        # Restored unknown settlements remain closed to automated execution.
        assert poll_payments(restarted) and poll_payments(restarted)
        assert poll_analytics(restarted)
        with restarted() as db:
            assert db.scalar(text("SELECT status FROM payment_requests WHERE payment_id = :id"),
                             {"id": records["unknown_payment_id"]}) == "RECONCILIATION_REQUIRED"
            assert db.scalar(text("SELECT count(*) FROM simulated_payment_operations")) == 2
            assert db.scalar(text("SELECT count(*) FROM payment_requests WHERE status = 'PAID'")) == 1
        # The restored append-only trigger is functional too.
        with pytest.raises(DBAPIError, match="append-only"):
            with restored.begin() as db:
                db.execute(text("DELETE FROM audit_events"))
    finally:
        if restored is not None:
            restored.dispose()
        if created:
            with control.connect() as db:
                db.execute(text(f'DROP DATABASE "{target}" WITH (FORCE)'))
        control.dispose()
        pg("rm", "-f", archive)
