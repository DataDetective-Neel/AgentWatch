"""Run browser tests against a temporary PostgreSQL schema and the real API."""

import os
import shutil
import socket
import subprocess
import sys
from json import dumps
from pathlib import Path
from threading import Thread
from time import monotonic, sleep
from uuid import uuid4

import uvicorn
from alembic import command
from alembic.config import Config
from httpx2 import Client
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from backend.app.core.config import Settings
from backend.app.core.database import make_engine
from backend.app.core.security import hash_token
from backend.app.main import create_app
from backend.app.models import Role, Tenant, User, UserRole
from backend.app.models.analytics import RiskFinding
from backend.app.services.analytics_delivery import poll_analytics
from scripts.demo_payments import run_demo
from scripts.seed import TENANT_ID, seed_apex, seed_invoice_policy, seed_payment_roles, seed_vendor_policy

ROOT = Path(__file__).resolve().parents[1]


def browser_test(test_url: str) -> int:
    config = Config(str(ROOT / "backend/alembic.ini"))
    config.attributes["database_url"] = test_url
    command.upgrade(config, "head")
    engine = make_engine(test_url)
    sessions = sessionmaker(engine)
    try:
        with sessions.begin() as db:
            tokens = seed_apex(db)
            seed_vendor_policy(db)
            seed_invoice_policy(db)
            tokens.update(seed_payment_roles(db))
            other_token = "aw_user_" + uuid4().hex
            db.add(Tenant(id="second-company", name="Second Company"))
            db.flush()
            db.add(Role(tenant_id="second-company", name="COMPANY_ADMIN"))
            db.add(User(tenant_id="second-company", id="second-admin", token_hash=hash_token(other_token)))
            db.flush()
            db.add(UserRole(tenant_id="second-company", user_id="second-admin", role_name="COMPANY_ADMIN"))

        api = create_app(Settings(database_url=test_url, app_env="development"))
        server = uvicorn.Server(uvicorn.Config(api, log_level="warning", access_log=False))
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            base = f"http://127.0.0.1:{listener.getsockname()[1]}"
            thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
            thread.start()
            try:
                deadline = monotonic() + 15
                while not server.started and thread.is_alive() and monotonic() < deadline:
                    sleep(0.05)
                if not server.started:
                    raise RuntimeError("Local test API failed to start")
                with Client(timeout=20) as client:
                    data = run_demo(client, base, sessions, {
                        "admin": tokens["company-admin"], "finance": tokens["finance-manager"],
                        "vendor": tokens["vendor-agent-01"], "invoice": tokens["invoice-agent-01"],
                        "payment": tokens["payment-agent-01"], "bank": tokens["payment-bank-verifier"],
                    }, console=True)
                if not poll_analytics(sessions) or not poll_analytics(sessions):
                    raise RuntimeError("Local analytics worker could not process browser fixtures")
                with sessions() as db:
                    finding = db.scalar(select(RiskFinding).where(
                        RiskFinding.tenant_id == TENANT_ID, RiskFinding.rule_id == "R1",
                        RiskFinding.payment_id == data["finance_payment_id"],
                    ))
                    if finding is None:
                        raise RuntimeError("Expected bank-change finding for the browser demo")
                    data["risk_finding_id"] = str(finding.finding_id)
                npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
                if npm is None:
                    raise RuntimeError("npm must be installed for the browser tests")
                env = os.environ | {
                    "AGENTWATCH_API_TARGET": base,
                    "AW_E2E_DATA": dumps(data),
                    "AW_E2E_ADMIN": tokens["company-admin"],
                    "AW_E2E_FINANCE": tokens["finance-manager"],
                    "AW_E2E_REVIEWER": tokens["department-manager"],
                    "AW_E2E_OTHER_ADMIN": other_token,
                }
                return subprocess.run([npm, "run", "test:e2e", "--", *sys.argv[1:]], cwd=ROOT / "frontend", env=env).returncode
            finally:
                server.should_exit = True
                thread.join(timeout=10)
    finally:
        engine.dispose()


def main() -> int:
    url = make_url(os.environ.get("TEST_DATABASE_URL") or Settings().database_url)
    schema = f"browser_{uuid4().hex}"
    test_url = url.update_query_dict({"options": f"-csearch_path={schema}"}).render_as_string(hide_password=False)
    engine = create_engine(url, hide_parameters=True)
    try:
        with engine.begin() as connection:
            connection.execute(text(f"CREATE SCHEMA {schema}"))
        try:
            return browser_test(test_url)
        finally:
            with engine.begin() as connection:
                connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
