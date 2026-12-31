import os
import sys
from pathlib import Path

import psycopg
import pytest

sys.path.insert(0, str(Path(__file__).parent))
NAME = os.environ.get("TEST_DATABASE_NAME", "tarnfield_test")  # give each run its own to run several at once
SERVER = os.environ.get("TEST_DATABASE_SERVER", "postgres://postgres@127.0.0.1:5544")
os.environ["DATABASE_URL"] = f"{SERVER}/{NAME}"
for k in ("GOOGLE_GENERATIVE_AI_API_KEY", "GEMINI_API_KEY", "RESEND_API_KEY", "POLICY_API_URL"):
    os.environ.pop(k, None)


@pytest.fixture(scope="session")
def database():
    with psycopg.connect(f"{SERVER}/postgres", autocommit=True) as c:
        c.execute(f"drop database if exists {NAME} with (force)")
        c.execute(f"create database {NAME}")
    with psycopg.connect(f"{SERVER}/{NAME}", autocommit=True) as c:  # another project already uses this database
        c.execute("create table users (id serial primary key, email text); insert into users(email) values ('someone@else.example')")
    yield
    from app import db
    if db._pool:
        db._pool.close()


@pytest.fixture
def world(database):
    """A clean app with scripted agents and the policy system reached through its real API."""
    import httpx
    from fastapi.testclient import TestClient

    import scripted
    from app import actions, agents, policy
    from app.db import one, q
    from app.main import app

    class Wire(httpx.BaseTransport):
        client = TestClient(app)

        def handle_request(self, request):
            r = self.client.request(request.method, request.url.raw_path.decode(), content=request.read(), headers=dict(request.headers))
            return httpx.Response(r.status_code, content=r.content)

    policy.transport = Wire()
    agents.test_models = scripted.models()
    agents.RETRY_WAIT = 0
    actions.reset_demo(one("select * from users where role='super'"))
    q("delete from emails")
    yield
    agents.test_models, policy.transport = None, None


def run_all():
    from app import pipeline
    for _ in range(80):
        if pipeline.tick()["did"] is None:
            return


def person(first: str) -> dict:
    from app.db import must
    return must("select * from users where name like %s", [first + "%"])
