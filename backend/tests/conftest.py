import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from backend.app.core.config import Settings
from backend.app.main import create_app
from scripts.seed import seed_apex


@pytest.fixture
def database():
    url = make_url(os.environ.get("TEST_DATABASE_URL") or Settings().database_url)
    schema = f"test_{uuid4().hex}"
    test_url = url.update_query_dict({"options": f"-csearch_path={schema}"})
    test_url = test_url.render_as_string(hide_password=False)
    control = create_engine(url, hide_parameters=True)
    engine = create_engine(test_url, hide_parameters=True)
    with control.begin() as connection:
        connection.execute(text(f"CREATE SCHEMA {schema}"))

    try:
        config = Config("backend/alembic.ini")
        config.attributes["database_url"] = test_url
        command.upgrade(config, "head")
        yield test_url, sessionmaker(engine)
    finally:
        engine.dispose()
        with control.begin() as connection:
            connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        control.dispose()


@pytest.fixture
def api(database):
    url, sessions = database
    with sessions.begin() as session:
        tokens = seed_apex(session)
    with TestClient(create_app(Settings(database_url=url, app_env="development")),
                    raise_server_exceptions=False) as client:
        yield client, tokens, sessions


def auth(tokens, identity):
    return {"Authorization": f"Bearer {tokens[identity]}"}


def race(action, *inputs):
    ready = Barrier(len(inputs), timeout=15)

    def run(value):
        ready.wait()
        return action(value)

    with ThreadPoolExecutor(max_workers=len(inputs)) as pool:
        return list(pool.map(run, inputs))
