"""Stand-in for Tarnfield's real policy system: its own tables, its own API and its own page.

Nothing here is imported by the underwriting code. To connect the real system, set POLICY_API_URL and POLICY_API_KEY.
"""
import hmac
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from .db import must, one, q
from .policy import api_key
from .rules import name_key

STATUSES = ("Under review", "Referred", "Approved to quote", "Declined", "Returned to assistant", "Closed")


def log(request: Request, status: int, note: str = ""):
    q("insert into policy_system_full.api_log(method,path,status,note) values (%s,%s,%s,%s)", [request.method, request.url.path, status, note[:200]])


def guard(request: Request):
    if not hmac.compare_digest(request.headers.get("authorization", "").encode(), f"Bearer {api_key()}".encode()):
        log(request, 401, "Wrong or missing key")
        raise HTTPException(401, "Wrong or missing key")


router = APIRouter(prefix="/api/policy-system/v1", dependencies=[Depends(guard)])


class Record(BaseModel):
    insured: str
    status: str
    details: dict[str, Any] = {}
    decided_by: str | None = None
    decision_reason: str | None = None


@router.get("/policies")
def find_policies(request: Request, insured: str):
    key = name_key(insured)
    rows = [p for p in q("select * from policy_system_full.policies order by effective desc") if key and (key in name_key(p["insured"]) or name_key(p["insured"]) in key)]
    log(request, 200, f'{len(rows)} found for "{insured}"')
    return {"policies": [{**p, "effective": str(p["effective"]), "expires": str(p["expires"])} for p in rows]}


@router.put("/submissions/{ref}")
def put_submission(request: Request, ref: str, r: Record):
    if r.status not in STATUSES:
        log(request, 422, f"Unknown status {r.status}")
        raise HTTPException(422, f"Unknown status. Use one of: {', '.join(STATUSES)}")
    new = one("select 1 from policy_system_full.submissions where external_ref=%s", [ref]) is None
    row = must("""insert into policy_system_full.submissions(external_ref,insured,status,details,decided_by,decision_reason) values (%s,%s,%s,%s,%s,%s)
        on conflict (external_ref) do update set insured=excluded.insured, status=excluded.status, details=excluded.details,
        decided_by=excluded.decided_by, decision_reason=excluded.decision_reason, updated_at=now() returning record_no""",
               [ref, r.insured, r.status, Jsonb(r.details), r.decided_by, r.decision_reason])
    log(request, 201 if new else 200, f"{ref} {'created' if new else 'updated'}: {r.status}")
    return {"record_no": row["record_no"], "created": new}


@router.get("/submissions/{ref}")
def get_submission(request: Request, ref: str):
    row = one("select * from policy_system_full.submissions where external_ref=%s", [ref])
    log(request, 200 if row else 404, ref)
    if not row:
        raise HTTPException(404, "No such record")
    return row
