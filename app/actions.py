"""What people can do. Every function checks the person's role again, whatever the screen showed them."""
import re
from datetime import datetime, timezone
from uuid import uuid4

import httpx
from psycopg.types.json import Jsonb

from . import edition, history, inbox, logins, pipeline, policy
from .agents import FIELDS, NUMERIC
from .db import audit, must, one, q, tx
from .guide import LABELS, RULES, clauses_for, money
from .guide_full import CLASSES, LABELS_FULL, RULES_FULL, STANCE, clauses_full
from .rules import num, tax_key, to_date


class NotAllowed(Exception):
    """Shown to the person as it is, so it must say what to do instead."""


def need(user: dict, *roles: str):
    if user["role"] not in roles:
        raise NotAllowed("Your role cannot do this.")


def _reason(text: str, least: int = 10) -> str:
    text = (text or "").strip()
    if len(text) < least:
        raise NotAllowed("Please write a short reason, so that others can follow it later.")
    return text[:4000]


def _case(ref: str, *statuses: str) -> dict:
    s = must("select * from submissions where ref=%s", [ref])
    if statuses and s["status"] not in statuses:
        raise NotAllowed("This submission has moved on since you opened it. Reload the page to see where it is.")
    return s


# --- held email -------------------------------------------------------------------------------------------------------

def release(user: dict, email_id: int, reason: str):
    need(user, "assistant", "super")
    m = must("select * from emails where id=%s", [email_id])
    if m["critical"] and user["role"] != "super":
        raise NotAllowed("This email has a critical warning. Only the platform administrator can release it.")
    reason = _reason(reason)
    if not one("update emails set verdict='released', reviewed_by=%s, reviewed_reason=%s, reviewed_at=now() where id=%s and verdict='held' returning id", [user["id"], reason, email_id]):
        raise NotAllowed("Someone already dealt with this email.")
    audit(user, "Email released", email=email_id, detail={"reason": reason, "warnings": [s["title"] for s in m["signals"] if s["level"] in ("critical", "high")]})
    pipeline.accept(email_id, user)


def reject(user: dict, email_id: int, reason: str):
    need(user, "assistant", "super")
    if not one("update emails set verdict='rejected', reviewed_by=%s, reviewed_reason=%s, reviewed_at=now() where id=%s and verdict='held' returning id", [user["id"], (reason or "").strip()[:2000], email_id]):
        raise NotAllowed("Someone already dealt with this email.")
    audit(user, "Email rejected", email=email_id, detail={"reason": reason})


# --- underwriting assistant -------------------------------------------------------------------------------------------

def correct(user: dict, ref: str, field: str, value: str, note: str):
    need(user, "assistant")
    s = _case(ref, "assistant", "waiting_broker")
    if field not in FIELDS and field != "total_insured_value":
        raise NotAllowed("There is no such detail.")
    value, note = value.strip(), _reason(note, 5)
    if field in NUMERIC or field == "total_insured_value":
        n = num(value)
        if n is None or n < 0:
            raise NotAllowed("Enter a number, for example 8600000.")
        value = str(int(n))
    start = to_date(value) if field == "effective_date" else None
    if field == "effective_date":
        if not start:
            raise NotAllowed("Enter the date as year-month-day, for example 2027-02-01.")
        value = start.isoformat()
    if field == "tax_id" and not tax_key(value):
        raise NotAllowed("A federal tax ID has nine digits.")
    old = one("select * from extracted_values where submission_id=%s and field=%s and current", [s["id"], field])
    with tx() as c:
        q("update extracted_values set current=false where submission_id=%s and field=%s", [s["id"], field], c)
        q("insert into extracted_values(submission_id,round,field,value,document_id,page,quote,check_result,set_by,note) values (%s,%s,%s,%s,%s,%s,%s,'person',%s,%s)",
          [s["id"], s["round"], field, value, old and old["document_id"], old and old["page"], old and old["quote"], user["id"], note], c)
        if field == "insured_name":
            q("update submissions set insured=%s where id=%s", [value, s["id"]], c)
        if field == "state":
            q("update submissions set state=%s where id=%s", [value.upper()[:2], s["id"]], c)
        if field == "effective_date":
            q("update submissions set effective=%s where id=%s", [start, s["id"]], c)
        audit(user, "Detail corrected", submission=s["id"], detail={"field": field, "from": old and old["value"], "to": value, "why": note}, c=c)
    if field == "tax_id":
        history.link(s["id"])
    pipeline.recheck(s["id"])
    if field in ("insured_name", "effective_date", "tax_id"):
        pipeline.recheck_linked(s["id"])


def settle(user: dict, ref: str, finding_id: int, note: str):
    need(user, "assistant", "underwriter", "authority")
    s = _case(ref, *{"assistant": ("assistant", "waiting_broker"), "underwriter": ("underwriter",), "authority": ("referred",)}[user["role"]])
    note = _reason(note, 5)
    if one("select 1 from findings where id=%s and source='rule' and title like 'Same business as %%'", [finding_id]):
        raise NotAllowed("Choose which submission goes on, so that the other one is closed too.")
    f = one("update findings set resolved_by=%s, resolution=%s, resolved_at=now() where id=%s and submission_id=%s and resolved_at is null returning title", [user["id"], note, finding_id, s["id"]])
    if f:
        audit(user, "Finding settled", submission=s["id"], detail={"finding": f["title"], "how": note})


def choose_broker(user: dict, ref: str, other_ref: str, keep: str, note: str) -> str:
    """Two brokers, one business. A person says which submission goes on. The other one is closed, not deleted."""
    need(user, "assistant", "underwriter", "authority")
    mine = {"assistant": ("assistant", "waiting_broker"), "underwriter": ("underwriter",), "authority": ("referred",)}[user["role"]]
    s, note = _case(ref, *mine), _reason(note)
    if user["role"] == "underwriter" and s["owner_id"] != user["id"]:
        raise NotAllowed("This submission is assigned to another underwriter.")
    other = next((x for x in pipeline.similar(s["id"]) if x["ref"] == other_ref and x["relation"] == "duplicate"), None)
    if not other or keep not in (ref, other_ref):
        raise NotAllowed("That submission has moved on since you opened this page. Reload it to see where things are.")
    if other["status"] == "preparing":
        raise NotAllowed(f"The agents are still reading {other_ref}. Wait until both can be compared.")
    if user["role"] == "assistant" and other["status"] in ("underwriter", "referred"):
        raise NotAllowed(f"{other_ref} is already with {'an underwriter' if other['status'] == 'underwriter' else 'higher authority'}, so they choose. Pass this one on, or ask them.")
    keeps, closes = (s, other) if keep == ref else (other, s)
    with tx() as c:
        if not one("update submissions set status='closed', closed_reason=%s where id=%s and status = any(%s) returning id", [note, closes["id"], list(pipeline.OPEN)], c):
            raise NotAllowed("That submission has moved on since you opened this page.")
        q("""update findings set resolved_by=%s, resolution=%s, resolved_at=now() where submission_id=%s and kind='duplicate' and source='rule' and resolved_at is null and title like %s""",
          [user["id"], note, keeps["id"], f"% {closes['ref']}"], c)
        audit(user, "Kept over another submission", submission=keeps["id"], detail={"closed": closes["ref"], "reason": note}, c=c)
        audit(user, "Closed: another submission was kept", submission=closes["id"], detail={"kept": keeps["ref"], "reason": note}, c=c)
    pipeline.recheck(keeps["id"])
    pipeline.recheck_linked(closes["id"])
    if closes.get("policy_sync") or must("select policy_sync from submissions where id=%s", [closes["id"]])["policy_sync"]:
        sync_policy(closes["id"], "Closed", user["name"], note)
    return keeps["ref"]


def reopen(user: dict, ref: str, note: str):
    need(user, "assistant")
    s, note = _case(ref, "closed"), _reason(note)
    q("update submissions set status='assistant', closed_reason=null where id=%s", [s["id"]])
    audit(user, "Reopened", submission=s["id"], detail={"reason": note})
    for x in pipeline.similar(s["id"]):  # the earlier choice no longer stands, so the other side is paused again
        if x["status"] in pipeline.OPEN:
            q("update findings set resolved_by=null, resolution=null, resolved_at=null where submission_id=%s and source='rule' and kind='duplicate' and title like %s", [x["id"], f"% {ref}"])
    pipeline.recheck(s["id"])
    pipeline.recheck_linked(s["id"])
    if s["policy_sync"]:
        sync_policy(s["id"], "Under review")


def add_files(user: dict, ref: str, files: list[tuple[str, bytes]], note: str):
    """Files a person fetched themselves, for example from a link. They go through the same checks as any email."""
    need(user, "assistant")
    s = _case(ref, "assistant", "waiting_broker")
    if not files:
        raise NotAllowed("Add at least one file.")
    inbox.store(provider_id=f"upload:{uuid4()}", source="upload", from_name=user["name"], from_addr=s["broker_email"], subject=f"[{ref}] Files added by {user['name']}", body=note.strip() or "Files added by hand.", files=files, actor=user)


def rerun(user: dict, ref: str):
    need(user, "assistant")
    s = _case(ref, "assistant", "waiting_broker")
    guide = must("select max(version) v from guide_versions")["v"]
    q("update submissions set stage=%s, status='preparing', attempts=0, last_error=null, guide_version=%s where id=%s", ["read" if s["stage"] == "failed" and s["insured"] == "Reading…" else "analyse", guide, s["id"]])
    audit(user, "Asked the agents to run again", submission=s["id"])


def ask_broker(user: dict, ref: str, subject: str, body: str) -> dict:
    need(user, "assistant")
    s = _case(ref, "assistant")
    subject, body = subject.strip()[:300], _reason(body, 20)
    if f"[{ref}]" not in subject:
        subject = f"[{ref}] {subject}"
    if any(n.lower() in f"{subject}\n{body}".lower() for o in pipeline.similar(s["id"]) if o["other_broker"] for n in (o["ref"], o["broker_name"], o["broker_email"].rsplit("@", 1)[-1]) if n):
        raise NotAllowed("This message names another broker or their submission. Take that out first: brokers must not learn about each other from us.")
    if history.tells(s["id"], f"{subject}\n{body}"):
        raise NotAllowed("This message uses something from our own history of this business, such as an earlier name or decision. Ask openly instead: every name used under this tax ID, and loss runs from every insurer.")
    draft = one("select * from broker_requests where submission_id=%s and status='draft' order by id desc limit 1", [s["id"]])
    origin = must("select message_id, source from emails where id=%s", [s["email_id"]])
    with tx() as c:
        if not one("update submissions set status='waiting_broker', first_response_at=coalesce(first_response_at,now()) where id=%s and status='assistant' returning id", [s["id"]], c):
            raise NotAllowed("This submission has moved on since you opened it.")
        if draft:
            rid = draft["id"]
            q("update broker_requests set final_subject=%s, final_body=%s, status='sent', approved_by=%s, sent_at=now() where id=%s", [subject, body, user["id"], rid], c)
        else:
            rid = must("insert into broker_requests(submission_id,round,draft_subject,draft_body,final_subject,final_body,status,approved_by,sent_at) values (%s,%s,'','',%s,%s,'sent',%s,now()) returning id", [s["id"], s["round"], subject, body, user["id"]], c)["id"]
        # Only ever goes back to the address that wrote to us.
    # A typed-in address is never mailed, or this public demo could be used to write to strangers.
    if origin["source"] == "upload":
        delivery = {"sent": False, "note": "Recorded only. This submission was added by hand, so please send the message from your own mail."}
    else:
        delivery = inbox.send(s["broker_email"], subject, body, origin["message_id"])
    q("update broker_requests set delivery=%s where id=%s", [Jsonb(delivery), rid])
    audit(user, "Broker request approved", submission=s["id"], detail={"to": s["broker_email"], "edited": bool(draft) and draft["draft_body"].strip() != body, "delivery": delivery["note"]})
    return delivery


def hand_over(user: dict, ref: str, underwriter_id: int, note: str):
    need(user, "assistant")
    s = _case(ref, "assistant", "waiting_broker")
    uw = one("select * from users where id=%s and role='underwriter' and active", [underwriter_id])
    if not uw:
        raise NotAllowed("Choose an underwriter.")
    open_stops = [f["title"] for f in q("select title from findings where submission_id=%s and round=%s and severity='stop' and resolved_at is null", [s["id"], s["round"]])]
    if open_stops:
        note = _reason(note)
    q("update submissions set status='underwriter', owner_id=%s, first_response_at=coalesce(first_response_at,now()) where id=%s", [uw["id"], s["id"]])
    audit(user, "Passed to underwriter", submission=s["id"], detail={"to": uw["name"], "note": note, "still_open": open_stops})
    sync_policy(s["id"], "Under review")


# --- decisions ---------------------------------------------------------------------------------------------------------

SAME = {"quote": "quote", "decline": "decline", "refer": "refer", "return": "ask_broker"}


def decide(user: dict, ref: str, outcome: str, reason: str):
    need(user, "underwriter", "authority")
    s = _case(ref, "underwriter" if user["role"] == "underwriter" else "referred")
    if user["role"] == "underwriter" and s["owner_id"] != user["id"]:
        raise NotAllowed("This submission is assigned to another underwriter.")
    if outcome not in SAME:
        raise NotAllowed("Choose a decision.")
    reason = _reason(reason, 15)
    rec = one("select * from recommendations where submission_id=%s order by id desc limit 1", [s["id"]])
    if outcome == "quote":
        stops = q("select title from findings where submission_id=%s and round=%s and severity='stop' and resolved_at is null", [s["id"], s["round"]])
        if stops:
            raise NotAllowed(f"Settle this first, or choose another decision: {'; '.join(f['title'] for f in stops)}.")
    if user["role"] == "underwriter" and outcome in ("quote", "decline") and user["tiv_limit"] is not None and (s["tiv"] is None or s["tiv"] > user["tiv_limit"]):
        raise NotAllowed(f"Total insured value is {money(s['tiv'])}. Your limit is {money(user['tiv_limit'])}. Refer it instead.")
    status = {"quote": "quoted", "decline": "declined", "refer": "referred", "return": "assistant"}[outcome]
    with tx() as c:
        q("select 1 from submissions where id=%s for update", [s["id"]], c)
        q("insert into decisions(submission_id,user_id,role,outcome,reason,guide_version,recommendation_id,agreed,snapshot) values (%s,%s,'',%s,%s,%s,%s,%s,%s)",
          [s["id"], user["id"], outcome, reason, s["guide_version"], rec and rec["id"], (rec["outcome"] == SAME[outcome]) if rec else None, Jsonb(snapshot(s["id"]))], c)
        q("update submissions set status=%s where id=%s", [status, s["id"]], c)
        audit(user, {"quote": "Approved to quote", "decline": "Declined", "refer": "Referred to higher authority", "return": "Returned to the assistant"}[outcome], submission=s["id"],
              detail={"reason": reason, "recommended": rec and rec["outcome"], "limit": user["tiv_limit"], "tiv": s["tiv"]}, c=c)
    sync_policy(s["id"], {"quote": "Approved to quote", "decline": "Declined", "refer": "Referred", "return": "Returned to assistant"}[outcome], user["name"], reason)


def snapshot(sid: int) -> dict:
    """Exactly what the person had in front of them when they decided."""
    import json
    s = must("select * from submissions where id=%s", [sid])
    def rows(sql):
        return q(sql, [sid])
    out = {
        "submission": {k: s[k] for k in ("ref", "insured", "broker_name", "broker_email", "round", "tiv", "guide_version")},
        "values": rows("select field,value,check_result,document_id,page,quote,note from extracted_values where submission_id=%s and current order by id"),
        "locations": [r for r in rows("select * from locations where submission_id=%s order by id") if r["round"] == s["round"]],
        "claims": [r for r in rows("select * from claims where submission_id=%s order by id") if r["round"] == s["round"]],
        "findings": rows("select round,source,severity,kind,title,detail,clause,evidence,resolution from findings where submission_id=%s order by id"),
        "recommendation": one("select id,outcome,summary,reasons_for,reasons_against,revised,review_note,analysis from recommendations where submission_id=%s order by id desc limit 1", [sid]),
        "documents": rows("select id,filename,kind,sha256 from documents where submission_id=%s order by id"),
        "agent_runs": rows("select id,agent,model,prompt_version,status from agent_runs where submission_id=%s order by id"),
    }
    return json.loads(json.dumps(out, default=str))


def sync_policy(sid: int, status: str | None = None, by: str | None = None, reason: str | None = None):
    """Send the approved details to the policy system. If it fails, the submission says so and can be sent again."""
    s = must("select * from submissions where id=%s", [sid])
    prev = s["policy_sync"] or {}
    status = status or prev.get("status", "Under review")
    by, reason = by or prev.get("by"), reason or prev.get("reason")
    v = {k: x["value"] for k, x in pipeline.values_of(sid).items()}
    details = {k: v.get(k) for k in ("mailing_address", "state", "operations", "class_code", "revenue", "lines_requested", "effective_date", "gl_occurrence_limit", "property_deductible")} | {"total_insured_value": s["tiv"], "broker": s["broker_name"], "broker_email": s["broker_email"]}
    state = {"status": status, "by": by, "reason": reason, "at": datetime.now(timezone.utc).isoformat()}
    try:
        r = policy.send(s["ref"], {"insured": s["insured"], "status": status, "details": details, "decided_by": by, "decision_reason": reason})
        state |= {"ok": True, "record_no": r["record_no"]}
    except httpx.HTTPError as e:
        state |= {"ok": False, "why": type(e).__name__, "record_no": prev.get("record_no")}
    q("update submissions set policy_sync=%s where id=%s", [Jsonb(state), sid])
    audit("System", "Policy system updated" if state["ok"] else "Policy system could not be updated", submission=sid, detail=state)


def same_as_business(user: dict, ref: str, business_id: int, note: str):
    """Full version: there was no tax ID, and a person says which business this is."""
    need(user, "assistant", "underwriter", "authority")
    s, note = _case(ref), _reason(note)
    if business_id not in {b["id"] for b in history.maybe(s["id"])}:
        raise NotAllowed("That business does not match this submission any more. Reload the page.")
    history.confirm(user, s["id"], business_id, note)
    pipeline.recheck(s["id"])


def resend_policy(user: dict, ref: str):
    need(user, "assistant", "underwriter", "authority")
    sync_policy(_case(ref)["id"])


# --- super user --------------------------------------------------------------------------------------------------------

def _limit(role: str, limit: str):
    n = num(limit) if role == "underwriter" else None
    if role == "underwriter" and (n is None or n < 0):
        raise NotAllowed("An underwriter needs a limit, for example 10000000.")
    return n


def _password(password: str) -> str:
    if len(password) < logins.MIN_LENGTH:
        raise NotAllowed(f"Use a password of at least {logins.MIN_LENGTH} characters.")
    return logins.hash_password(password)


def add_user(user: dict, name: str, title: str, email: str, role: str, password: str, limit: str = "") -> int:
    need(user, "super")
    email = email.strip().lower()
    if role not in ("assistant", "underwriter", "authority", "super"):
        raise NotAllowed("Choose a role.")
    if not name.strip() or not title.strip() or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise NotAllowed("Enter a name, a title and a full email address.")
    if one("select 1 from users where lower(email)=%s", [email]):
        raise NotAllowed("Someone already signs in with that email.")
    n, hashed = _limit(role, limit), _password(password)
    uid = must("insert into users(name,title,email,role,tiv_limit,password_hash) values (%s,%s,%s,%s,%s,%s) returning id", [name.strip(), title.strip(), email, role, n, hashed])["id"]
    audit(user, "Person added", detail={"who": name.strip(), "role": role, "limit": n})
    return uid


def save_user(user: dict, uid: int, active: bool, limit: str, name: str, title: str, password: str = ""):
    need(user, "super")
    old = must("select * from users where id=%s", [uid])
    if uid == user["id"] and not active:
        raise NotAllowed("You cannot switch yourself off.")
    if old["demo"] and (password or not active):
        raise NotAllowed("This is a shared demo login from the README, so it stays on and keeps its password. Add a person to try this.")
    n = _limit(old["role"], limit)
    hashed = _password(password) if password else old["password_hash"]
    q("update users set active=%s, tiv_limit=%s, name=%s, title=%s, password_hash=%s where id=%s", [active, n, name.strip() or old["name"], title.strip() or old["title"], hashed, uid])
    if not active or password:
        q("delete from sessions where user_id=%s", [uid])
    audit(user, "Person changed", detail={"who": old["name"], "active": [old["active"], active], "limit": [old["tiv_limit"], n], "password_changed": bool(password)})


def publish_guide(user: dict, form: dict, note: str) -> int:
    need(user, "super")
    note = _reason(note)
    start, labels = (RULES_FULL, LABELS_FULL) if edition.full() else (RULES, LABELS)
    rules: dict = {}
    for k, old in start.items():
        if k == "classes":  # only the stances that differ from the ones we start with
            rules[k] = {c["id"]: form[c["id"]] for c in CLASSES if form.get(c["id"]) in STANCE and form[c["id"]] != c["stance"]}
            continue
        raw = str(form.get(k, "")).strip()
        if isinstance(old, list):
            rules[k] = [x.strip().upper() if k.endswith("_states") else x.strip().lower() for x in raw.replace("\n", ",").split(",") if x.strip()]
        else:
            n = num(raw)
            if n is None or n < 0:
                raise NotAllowed(f"{labels[k]} needs a number.")
            rules[k] = int(n) if float(n).is_integer() else n
    with tx() as c:
        q("select pg_advisory_xact_lock(771002)", [], c)
        v = must("select max(version)+1 v from guide_versions", [], c)["v"]
        q("insert into guide_versions(version,published_by,note,rules,clauses) values (%s,%s,%s,%s,%s)", [v, user["id"], note, Jsonb(rules), Jsonb((clauses_full if edition.full() else clauses_for)(rules))], c)
        audit(user, "Appetite guide published", detail={"version": v, "note": note}, c=c)
    return v


def reset_demo(user: dict):
    """Clears submissions and mail so the demo can start fresh. People, limits, brokers and guides stay."""
    need(user, "super")
    with tx() as c:
        q("set local app.demo_reset = 'on'", [], c)
        for t in ("audit_events", "decisions", "broker_requests", "recommendations", "findings", "claims", "locations", "extracted_values", "agent_runs", "document_pages"):
            q(f"delete from {t}", [], c)
        q("delete from documents", [], c)
        q("update emails set submission_id=null", [], c)
        q("delete from submissions", [], c)
        if edition.full():  # what Tarnfield knew before the app stays
            q("delete from businesses b where not exists (select 1 from past_records p where p.business_id=b.id)", [], c)
        q("update emails set body='', html='', opinion=null, signals='[]', verdict='rejected', reviewed_reason='Cleared by a demo reset' where source='email'", [], c)
        q("delete from emails where source<>'email'", [], c)
        q("delete from policy_system.submissions", [], c)
        q("delete from policy_system.api_log", [], c)
        q("delete from settings where key='paused'", [], c)
        audit(user, "Demo data cleared", c=c)
