"""Postgres access. Tables and starting data are created the first time a server touches the database."""
import hashlib
import os
import pathlib
import threading
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg.adapt import Loader
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

Row = dict[str, Any]
HERE = pathlib.Path(__file__).parent
SCHEMA = (HERE / "schema.sql").read_text()
SPACE = "tarnfield_full"  # our own Postgres schema, so a database shared with another project is safe. The policy system stand-in has "policy_system_full"
_pool: Any = None
_lock = threading.Lock()


class _Numeric(Loader):
    """Every amount here is whole dollars, so numeric becomes int when it can."""

    def load(self, data):
        n = float(bytes(data))
        return int(n) if n.is_integer() else n


def _configure(conn: psycopg.Connection):
    conn.adapters.register_loader("numeric", _Numeric)
    conn.prepare_threshold = None  # needed behind Neon's connection pooler


def url() -> str:
    found = os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL")
    if not found:
        raise RuntimeError("DATABASE_URL is not set. Connect a Postgres database to this project, then redeploy.")
    return found


def pool() -> Any:
    global _pool
    with _lock:
        if _pool is None:
            p = ConnectionPool(url(), min_size=0, max_size=8, max_idle=60, timeout=20, open=True,
                               kwargs={"row_factory": dict_row}, configure=_configure, check=ConnectionPool.check_connection)
            try:
                _prepare(p)
            except Exception:
                p.close()
                raise
            _pool = p
        return _pool


def _prepare(p: Any):
    from .seed import seed

    version = hashlib.sha256(SCHEMA.encode()).hexdigest()[:16]
    with p.connection() as c:
        c.execute(f"set local search_path to {SPACE}")  # type: ignore[arg-type]
        exists = c.execute("select to_regclass(%s) t", [f"{SPACE}.settings"]).fetchone()
        if exists and exists["t"]:
            row = c.execute("select value from settings where key='schema'").fetchone()
            if row and row["value"] == version:
                return
        c.execute("select pg_advisory_xact_lock(771001)")
        c.execute(f"create schema if not exists {SPACE}")  # type: ignore[arg-type]
        c.execute(SCHEMA)  # type: ignore[arg-type]
        seed(c)
        c.execute("insert into settings(key,value) values ('schema',%s) on conflict (key) do update set value=excluded.value", [Jsonb(version)])


@contextmanager
def tx():
    """One transaction: everything inside is saved together or not at all."""
    with pool().connection() as c:
        c.execute(f"set local search_path to {SPACE}")  # type: ignore[arg-type]  # per transaction, because Neon's pooler shares sessions
        yield c


def q(sql: str, params: list | tuple = (), c: psycopg.Connection | None = None) -> list[Row]:
    if c is None:
        with tx() as c2:
            return q(sql, params, c2)
    cur = c.execute(sql, params or None)  # type: ignore[arg-type]
    return cur.fetchall() if cur.description else []  # type: ignore[return-value]


def one(sql: str, params: list | tuple = (), c: psycopg.Connection | None = None) -> Row | None:
    rows = q(sql, params, c)
    return rows[0] if rows else None


def must(sql: str, params: list | tuple = (), c: psycopg.Connection | None = None) -> Row:
    row = one(sql, params, c)
    if row is None:
        raise LookupError("Not found")
    return row


def audit(actor: str | Row, action: str, *, submission: int | None = None, email: int | None = None, detail: Row | None = None, c=None):
    """Write to the audit trail. A person is passed as their user row, an agent as 'Reader agent', code as 'System'."""
    if isinstance(actor, dict):
        kind, name, uid = "person", actor["name"], actor["id"]
    else:
        kind, name, uid = ("agent" if actor.endswith("agent") else "system"), actor, None
    q("insert into audit_events(actor_type,actor,user_id,submission_id,email_id,action,detail) values (%s,%s,%s,%s,%s,%s,%s)",
      [kind, name, uid, submission, email, action, Jsonb(detail or {})], c)


def setting(key: str, default: Any = None) -> Any:
    row = one("select value from settings where key=%s", [key])
    return row["value"] if row else default


def set_setting(key: str, value: Any, c=None):
    q("insert into settings(key,value) values (%s,%s) on conflict (key) do update set value=excluded.value, updated_at=now()", [key, Jsonb(value)], c)
