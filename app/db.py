"""Postgres access. Tables and starting data are created the first time a server touches the database."""
import hashlib
import os
import pathlib
import re
import threading
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg.adapt import Loader
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from . import edition

Row = dict[str, Any]
HERE = pathlib.Path(__file__).parent
SCHEMA = (HERE / "schema.sql").read_text()
SCHEMA_FULL = SCHEMA + (HERE / "schema_full.sql").read_text()
_pool: Any = None
_prepared: set[str] = set()  # the versions whose tables were checked by this server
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
        elif edition.space() not in _prepared:
            _prepare(_pool)
        return _pool


def in_edition(sql: str) -> str:
    """The stand-in policy system also exists once for each version."""
    return re.sub(r"\bpolicy_system\b", "policy_system_full", sql) if edition.full() else sql


def _prepare(p: Any):
    from .seed import seed

    schema, space = in_edition(SCHEMA_FULL if edition.full() else SCHEMA), edition.space()  # each version has its own Postgres schema, so a database shared with another project is safe
    version = hashlib.sha256(schema.encode()).hexdigest()[:16]
    with p.connection() as c:
        c.execute(f"set local search_path to {space}")  # type: ignore[arg-type]
        exists = c.execute("select to_regclass(%s) t", [f"{space}.settings"]).fetchone()
        if exists and exists["t"]:
            row = c.execute("select value from settings where key='schema'").fetchone()
            if row and row["value"] == version:
                _prepared.add(space)
                return
        c.execute("select pg_advisory_xact_lock(771001)")
        c.execute(f"create schema if not exists {space}")  # type: ignore[arg-type]
        c.execute(schema)  # type: ignore[arg-type]
        seed(c)
        c.execute("insert into settings(key,value) values ('schema',%s) on conflict (key) do update set value=excluded.value", [Jsonb(version)])
    _prepared.add(space)


@contextmanager
def tx():
    """One transaction: everything inside is saved together or not at all."""
    with pool().connection() as c:
        c.execute(f"set local search_path to {edition.space()}")  # type: ignore[arg-type]  # per transaction, because Neon's pooler shares sessions
        yield c


def q(sql: str, params: list | tuple = (), c: psycopg.Connection | None = None) -> list[Row]:
    if c is None:
        with tx() as c2:
            return q(sql, params, c2)
    cur = c.execute(in_edition(sql), params or None)  # type: ignore[arg-type]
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
