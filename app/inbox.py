"""The real inbox (Resend), uploads and samples. Everything arrives here first and is checked before it goes further."""
import json
import os
import pathlib
import re
from email.utils import parseaddr
from typing import Any

import httpx
from psycopg.types.json import Jsonb

from . import documents as docs
from . import edition, phishing
from .db import audit, must, one, q, set_setting, setting, tx

API = "https://api.resend.com"
SAMPLES = pathlib.Path(__file__).resolve().parent.parent / "samples"


def key() -> str | None:
    return os.environ.get("RESEND_API_KEY")


def address() -> str:
    return setting("inbox_address") or os.environ.get("INBOX_ADDRESS", "")


def _get(c: httpx.Client, path: str, **kw) -> Any:
    r = c.get(API + path, headers={"Authorization": f"Bearer {key()}"}, **kw)
    if r.status_code in (401, 403):
        raise RuntimeError("Resend refused the key. Reading mail needs a key with Full access, not Sending access.")
    if r.is_error:
        try:
            why = str(r.json().get("message", ""))
        except ValueError:
            why = ""
        raise RuntimeError(f"Resend answered {r.status_code}. {why}"[:200])
    return r.json()


def sync() -> int:
    """Fetch new mail. Safe to call at any time: each message is stored once."""
    if not key():
        return 0
    new = 0
    with httpx.Client(timeout=25) as c:
        listed = _get(c, "/emails/receiving", params={"limit": 25}).get("data") or []
        have = {r["provider_id"] for r in q("select provider_id from emails where provider_id = any(%s)", [[f"resend:{m['id']}" for m in listed]])}
        for m in reversed(listed):
            if f"resend:{m['id']}" not in have and fetch(m["id"], c):
                new += 1
    set_setting("inbox_checked", {"ok": True, "new": new})
    return new


def fetch(email_id: str, c: httpx.Client | None = None) -> bool:
    if c is None:
        with httpx.Client(timeout=25) as c2:
            return fetch(email_id, c2)
    m = _get(c, f"/emails/receiving/{email_id}")
    if f"[{'TCI' if edition.full() else 'TCF'}-" in (m.get("subject") or ""):
        return False  # both versions share one inbox: this is a reply to a question the other one asked
    files = []
    for a in m.get("attachments") or []:
        name = a.get("filename") or "attachment"
        if (a.get("size") or 0) > docs.MAX_FILE_BYTES or len(files) >= 12:
            files.append((name, b""))
            continue
        link = _get(c, f"/emails/receiving/{email_id}/attachments/{a['id']}")
        r = c.get(link["download_url"])  # a signed link: our key is not sent with it
        r.raise_for_status()
        files.append((name, r.content))
    name, addr = parseaddr(m.get("from") or "")
    headers = m.get("headers") or {}
    if isinstance(headers, list):
        headers = {h.get("name", ""): h.get("value", "") for h in headers}
    headers = {k.lower(): v for k, v in headers.items()}
    auth = m.get("authentication") or _auth_from_header(str(headers.get("authentication-results", "")))
    reply = m.get("reply_to")
    if isinstance(reply, list):
        reply = reply[0] if reply else ""
    to = m.get("to") or ""
    return store(provider_id=f"resend:{email_id}", source="email", from_name=name or parseaddr(str(headers.get("from", "")))[0], from_addr=addr,
                 to_addr=", ".join(to) if isinstance(to, list) else to, reply_to=parseaddr(reply or "")[1], subject=m.get("subject") or "",
                 body=m.get("text") or "", html=m.get("html") or "", message_id=m.get("message_id") or "", auth=auth, files=files, received_at=m.get("created_at")) is not None


def _auth_from_header(h: str) -> dict:
    return {k: v[1].lower() for k in ("spf", "dkim", "dmarc") if (v := re.search(rf"\b{k}=(\w+)", h, re.I))}


def store(*, provider_id: str, source: str, from_addr: str, files: list[tuple[str, bytes]], from_name="", to_addr="", reply_to="", subject="", body="", html="", message_id="", auth: dict | None = None, received_at=None, sample_key=None, actor: Any = "System") -> int | None:
    """Save the message and run the coded checks. Returns nothing if it was already stored."""
    def clean(s):
        return (s or "").replace("\x00", "")
    mail: dict[str, Any] = {"source": source, "from_name": clean(from_name), "from_addr": clean(from_addr).lower(), "reply_to": clean(reply_to), "subject": clean(subject)[:500], "body": clean(body)[:200_000], "html": clean(html)[:400_000], "auth": auth or {},
                            "files": [{"filename": re.sub(r"[\\/\x00-\x1f]", "_", n)[:180], "content": b, "mime": docs.sniff(b, n)} for n, b in files]}
    thread = find_thread(mail["subject"])
    signals = phishing.check_email(mail, q("select name,domain from brokers"), phishing.domain_of(thread["broker_email"]) if thread else None)
    for f in mail["files"]:
        if not f["content"]:
            signals.append({"level": "high", "id": "file-size", "title": "Attachment too large to check", "detail": f"{f['filename']} is over {docs.MAX_FILE_BYTES // 1024 // 1024} MB or beyond the first 12 files."})
    with tx() as c:
        row = one("""insert into emails(provider_id,source,sample_key,from_name,from_addr,to_addr,reply_to,subject,body,html,message_id,auth,received_at,score,critical,signals)
            values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,coalesce(%s::timestamptz,now()),%s,%s,%s) on conflict (provider_id) do nothing returning id""",
                  [provider_id, source, sample_key, mail["from_name"], mail["from_addr"], clean(to_addr), mail["reply_to"], mail["subject"], mail["body"], mail["html"], clean(message_id), Jsonb(mail["auth"]), received_at,
                   phishing.score(signals), any(s["level"] == "critical" for s in signals), Jsonb(signals)], c)
        if not row:
            return None
        for f in mail["files"]:
            q("insert into documents(email_id,filename,mime,size,sha256,content) values (%s,%s,%s,%s,%s,%s)", [row["id"], f["filename"], f["mime"], len(f["content"]), docs.sha256(f["content"]), f["content"]], c)
        audit(actor, "Email received" if source == "email" else "Submission added by hand" if source == "upload" else "Sample added", email=row["id"], detail={"from": mail["from_addr"], "subject": mail["subject"], "attachments": len(files)}, c=c)
        return row["id"]


def find_thread(subject: str) -> dict | None:
    m = re.search(rf"\[({edition.ref_prefix()}-\d+)\]", subject or "")
    return one("select * from submissions where ref=%s", [m[1]]) if m else None


def load(email_id: int) -> dict:
    m = must("select * from emails where id=%s", [email_id])
    m["files"] = [{**f, "content": bytes(f["content"])} for f in q("select * from documents where email_id=%s order by id", [email_id])]
    return m


def samples() -> list[dict]:
    return [s for s in json.loads((SAMPLES / "index.json").read_text()) if edition.full() or not s.get("full_only")]


def load_samples(keys: list[str], actor) -> int:
    n = 0
    for s in samples():
        if s["key"] not in keys:
            continue
        files = [(f, (SAMPLES / s["key"] / f).read_bytes()) for f in s["files"]]
        count = must("select count(*) n from emails where sample_key=%s", [s["key"]])["n"]
        n += store(provider_id=f"sample:{s['key']}:{count + 1}", source="sample", sample_key=s["key"], from_name=s["from_name"], from_addr=s["from_addr"], reply_to=s["reply_to"], subject=s["subject"],
                   body=s["body"], html=s["html"], auth=s["auth"], files=files, to_addr=address(), actor=actor) is not None
    return n


def send(to: str, subject: str, body: str, reply_to_message: str = "") -> dict:
    """Send a broker request. Reports plainly when nothing really left the building."""
    if to.endswith(".example"):
        return {"sent": False, "note": "Recorded only. This is a sample broker with a made-up address."}
    if not key():
        return {"sent": False, "note": "Recorded only. No email service is connected."}
    msg: dict[str, Any] = {"from": os.environ.get("MAIL_FROM") or "Tarnfield Submissions <onboarding@resend.dev>", "to": [to], "subject": subject, "text": body}
    if address():
        msg["reply_to"] = address()
    if reply_to_message:
        msg["headers"] = {"In-Reply-To": reply_to_message, "References": reply_to_message}
    try:
        r = httpx.post(f"{API}/emails", headers={"Authorization": f"Bearer {key()}"}, json=msg, timeout=20)
    except httpx.HTTPError as e:
        return {"sent": False, "note": f"Not sent: the email service did not answer ({type(e).__name__})."}
    if r.is_success:
        return {"sent": True, "id": r.json().get("id"), "note": f"Emailed to {to}."}
    try:
        why = r.json().get("message", "")
    except ValueError:
        why = ""
    return {"sent": False, "note": f"Not sent. The email service said: {why or r.status_code}"}
