"""TEMPORARY: lists the tables in this database, and drops unused ones by name. Stops working by itself after an hour."""
import hashlib
import hmac
import time

from fastapi import APIRouter, HTTPException, Request
from psycopg import sql

from .db import q, tx

router = APIRouter()
KEEP_SCHEMAS = {"tarnfield_full", "policy_system_full"}
KEEP_PUBLIC = {"users", "habits", "tasks", "habit_logs"}


def guard(request: Request):
    sent = hashlib.sha256(request.headers.get("x-check", "").encode()).hexdigest()
    if time.time() > 1798725406 or not hmac.compare_digest(sent, "a2163d753b0b3b62616b1743caa5112d996439d57eb83d98a53607ca2a80a690"):
        raise HTTPException(404)


def look(c):
    tables = q("""select n.nspname s, c.relname t, c.relkind::text k, c.oid::int oid,
        (select string_agg(attname, ',' order by attnum) from pg_attribute where attrelid=c.oid and attnum>0 and not attisdropped) cols,
        (select string_agg(p.pronamespace::regnamespace||'.'||p.proname, ',') from pg_trigger g join pg_proc p on p.oid=g.tgfoid where g.tgrelid=c.oid and not g.tgisinternal) triggers,
        (select string_agg(distinct confrelid::regclass::text, ',') from pg_constraint where conrelid=c.oid and contype='f') refers_to
        from pg_class c join pg_namespace n on n.oid=c.relnamespace
        where n.nspname !~ '^pg_' and n.nspname<>'information_schema' and c.relkind in ('r','p','v','m','f') order by 1, 4""", c=c)
    for t in tables:
        if t["k"] in "rp":
            t["rows"] = c.execute(sql.SQL("select count(*) n from {}").format(sql.Identifier(t["s"], t["t"]))).fetchone()["n"]
    functions = q("select n.nspname s, p.proname f, pg_get_function_identity_arguments(p.oid) args, l.lanname lang from pg_proc p join pg_namespace n on n.oid=p.pronamespace join pg_language l on l.oid=p.prolang where n.nspname !~ '^pg_' and n.nspname<>'information_schema' order by 1,2", c=c)
    return {"schemas": [r["n"] for r in q("select nspname n from pg_namespace where nspname !~ '^pg_' and nspname<>'information_schema' order by 1", c=c)], "tables": tables, "functions": functions}


@router.get("/api/unused-tables")
def listing(request: Request):
    guard(request)
    with tx() as c:
        return look(c)


@router.post("/api/unused-tables")
async def drop(request: Request):
    """All in one transaction and never with CASCADE, so anything unexpected that depends on these stops the whole step."""
    guard(request)
    ask = await request.json()
    tables, functions, schemas = [tuple(x) for x in ask["tables"]], [tuple(x) for x in ask["functions"]], ask["schemas"]
    for s, name in tables + functions:
        if s in KEEP_SCHEMAS or (s == "public" and name in KEEP_PUBLIC):
            raise HTTPException(400, "That one is in use")
    if set(schemas) & (KEEP_SCHEMAS | {"public"}):
        raise HTTPException(400, "That schema is in use")
    with tx() as c:
        before = look(c)
        c.execute(sql.SQL("drop table {} restrict").format(sql.SQL(", ").join(sql.Identifier(*t) for t in tables)))
        for f in functions:
            c.execute(sql.SQL("drop function {}() restrict").format(sql.Identifier(*f)))
        for s in schemas:
            c.execute(sql.SQL("drop schema {} restrict").format(sql.Identifier(s)))
        after = look(c)
        gone = set(tables)
        kept = [t for t in before["tables"] if (t["s"], t["t"]) not in gone]
        if kept != after["tables"]:
            raise HTTPException(409, "Something else changed, so nothing was dropped")
        return {"dropped": len(before["tables"]) - len(after["tables"]), **after}
