"""Client for the policy system. The rest of the app reaches that system only through these HTTP calls."""
import hashlib
import hmac
import os
from typing import Any

import httpx

from . import edition

transport: httpx.BaseTransport | None = None  # tests plug the stand-in in here


def api_key() -> str:
    """A shared key. If none is set, both sides derive the same one from the database address, which only the server knows."""
    if os.environ.get("POLICY_API_KEY"):
        return os.environ["POLICY_API_KEY"]
    from .db import url
    return hmac.new(url().encode(), b"policy-system", hashlib.sha256).hexdigest()


def base_url() -> str:
    if os.environ.get("POLICY_API_URL"):
        return os.environ["POLICY_API_URL"].rstrip("/")
    host = os.environ.get("VERCEL_PROJECT_PRODUCTION_URL") if os.environ.get("VERCEL_ENV") == "production" else os.environ.get("VERCEL_URL")
    return (f"https://{host}" if host else f"http://127.0.0.1:{os.environ.get('PORT', '8000')}") + edition.base() + "/api/policy-system/v1"


def call(method: str, path: str, **kw) -> Any:
    with httpx.Client(timeout=15, transport=transport) as c:
        r = c.request(method, base_url() + path, headers={"Authorization": f"Bearer {api_key()}"}, **kw)
        r.raise_for_status()
        return r.json()


def look_up(name: str) -> Any:
    try:
        return call("GET", "/policies", params={"insured": name})
    except httpx.HTTPError as e:
        return {"error": f"The policy system did not answer ({type(e).__name__}). Say that this check could not be done."}


def send(ref: str, record: dict) -> dict:
    """Create or update the record for a submission. Sending the same one twice changes nothing."""
    return call("PUT", f"/submissions/{ref}", json=record)
