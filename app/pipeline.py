"""Moves each email and submission through its stages. Every stage is saved, so a crash or a pause loses nothing.

email:       pending -> clear (becomes a submission) | held (waits for a person)
submission:  read -> analyse -> review -> done       (or failed, which goes to a person with what there is)
"""
from datetime import date, datetime, timedelta, timezone
from typing import Any

from psycopg.types.json import Jsonb

from . import agents, edition, history, inbox, phishing, policy
from . import documents as docs
from .db import audit, must, one, q, set_setting, setting, tx
from .guide import money
from .guide_full import classify, relevant
from .rules import address_key, allowed_outcomes, check_rules, incurred, name_key, relate, schedule_total, tax_key, tells_of_others, total_value
from .rules_full import against_history, more_rules

LEASE = "4 minutes 50 seconds"  # just under the longest a request may run
MAX_ATTEMPTS = 3
AGENT_STAGES = ("read", "analyse", "review")


# --- the clock ---------------------------------------------------------------------------------------------------------

def tick() -> dict:
    """Do at most one piece of work. Every open page calls this, and so does the inbox webhook."""
    note = _sync_if_due()
    _apply_new_checks()
    if not agents.ready():
        return {"did": None, "note": "The agents are waiting for a Gemini key. New mail stays unread until it is added."}
    paused = setting("paused")
    if paused and datetime.fromisoformat(paused["until"]) > datetime.now(timezone.utc):
        return {"did": None, "note": f"{paused['why']} Work resumes on its own."}
    if must("select (select count(*) from emails where lease_until > now()) + (select count(*) from submissions where lease_until > now()) n")["n"] >= 2:
        return {"did": None, "note": note}
    email = one(f"""update emails set lease_until=now()+interval '{LEASE}', attempts=attempts+1 where id=(
        select id from emails where verdict='pending' and (lease_until is null or lease_until < now()) order by id limit 1 for update skip locked) returning id, attempts""")
    if email:
        return {"did": _guarded(lambda: screen(email["id"]), "emails", email), "note": note}
    sub = one(f"""update submissions set lease_until=now()+interval '{LEASE}', attempts=attempts+1 where id=(
        select id from submissions where stage = any(%s) and (lease_until is null or lease_until < now()) order by id limit 1 for update skip locked) returning id, attempts, stage""", [list(AGENT_STAGES)])
    if sub:
        stage = {"read": read, "analyse": analyse, "review": review}[sub["stage"]]
        return {"did": _guarded(lambda: stage(sub["id"]), "submissions", sub), "note": note}
    return {"did": None, "note": note}


CHECKS = "2026-12-31 pairs"  # change this when the coded rules change, so that open submissions are checked again


def _apply_new_checks():
    """Runs once after an update: open submissions get the new coded checks without using any agent."""
    checks = CHECKS + (" and history, fairly, in proportion" if edition.full() else "")
    if not one("""insert into settings(key,value) values ('checks',%s) on conflict (key) do update set value=excluded.value, updated_at=now()
        where settings.value is distinct from excluded.value returning key""", [Jsonb(checks)]):
        return
    for s in q("select id,status from submissions where effective is null"):
        v = one("select value from extracted_values where submission_id=%s and field='effective_date' and current", [s["id"]])
        q("update submissions set effective=%s where id=%s", [_date(v and v["value"]), s["id"]])
    for s in q("select id from submissions where status = any(%s) and stage='done' order by id", [list(OPEN)]):
        recheck(s["id"])
        draft = one("select * from broker_requests where submission_id=%s and status='draft' order by id desc limit 1", [s["id"]])
        others = [o for o in similar(s["id"]) if o["other_broker"]]
        latest = must("select outcome,revised,summary,reasons_for,reasons_against,review_note from recommendations where submission_id=%s order by id desc limit 1", [s["id"]])
        if latest["revised"]:  # the Reviewer's complaint about an outcome that was then changed is no longer open
            q("delete from findings where submission_id=%s and source='reviewer' and resolved_at is null and title ilike '%%outcome%%'", [s["id"]])
        if agents.accuses(" ".join([latest["summary"], latest["review_note"] or "", *(p["text"] for p in latest["reasons_for"] + latest["reasons_against"])])):
            q("update submissions set stage='analyse', status='preparing' where id=%s and status='assistant'", [s["id"]])
            audit("System", "Asked the agents to run again", submission=s["id"], detail={"why": "The analysis accused someone instead of saying what differs"})
        elif edition.full() and latest["outcome"] == "ask_broker" and _only_tax_id(s["id"]):
            q("update submissions set stage='analyse', status='preparing' where id=%s and status='assistant'", [s["id"]])
            audit("System", "Asked the agents to run again", submission=s["id"], detail={"why": "The agents held it for a missing tax ID, which is not a reason on its own"})
        elif draft and (tells_of_others(text := f"{draft['draft_subject']}\n{draft['draft_body']}", others) or history.tells(s["id"], text)):  # written before this rule existed: write it again
            q("update submissions set stage='analyse', status='preparing' where id=%s and status='assistant'", [s["id"]])
            audit("System", "Asked the agents to run again", submission=s["id"], detail={"why": "The drafted request mentioned another broker's submission or our own history"})


def _only_tax_id(sid: int) -> bool:
    """Was the broker asked although no check found anything missing or contradictory, apart from the tax ID?"""
    found = q("select f.* from findings f join submissions s on s.id=f.submission_id and s.round=f.round where s.id=%s", [sid])
    asks = [f for f in found if f["severity"] != "note" and (f["kind"] in ("conflict", "security") or f["source"] == "rule" and f["kind"] in ("missing", "history")) and "tax id" not in f["title"].lower()]
    return not asks and any(f["source"] == "rule" and f["title"].startswith("No tax ID") for f in found)


def _sync_if_due() -> str:
    if not inbox.key():
        return ""
    due = one("""insert into settings(key,value,updated_at) values ('inbox_sync','{}',now()) on conflict (key) do update set updated_at=now()
        where settings.updated_at < now() - interval '15 seconds' returning key""")
    if due:
        try:
            inbox.sync()
        except Exception as e:
            set_setting("inbox_checked", {"ok": False, "why": str(e)[:200] if isinstance(e, RuntimeError) else f"The inbox did not answer ({type(e).__name__}). It is tried again every 15 seconds."})
            return "The inbox could not be checked. It will be tried again."
    return ""


def _guarded(work, table: str, row: dict) -> str:
    where = {"email": row["id"]} if table == "emails" else {"submission": row["id"]}
    try:
        work()
        q(f"update {table} set lease_until=null, attempts=0 where id=%s", [row["id"]])
        return "worked"
    except agents.Paused as e:
        q(f"update {table} set lease_until=null, attempts=attempts-1 where id=%s", [row["id"]])
        set_setting("paused", {"until": (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat(), "why": str(e)})
        return "paused"
    except Exception as e:
        why = f"{type(e).__name__}: {e}"[:400]
        q(f"update {table} set lease_until=null where id=%s", [row["id"]])
        audit("System", "Step failed", **where, detail={"attempt": row["attempts"], "why": why})
        if row["attempts"] >= MAX_ATTEMPTS:
            if table == "emails":
                _hold(row["id"], None, extra={"level": "high", "id": "agent-failed", "title": "The Security agent could not finish", "detail": "Held because it could not be checked."})
            else:
                q("update submissions set stage='failed', status='assistant', last_error=%s, prepared_at=coalesce(prepared_at,now()) where id=%s", [why, row["id"]])
                recheck(row["id"])
                audit("System", "Passed to a person unfinished", submission=row["id"], detail={"why": why})
        return "failed"


# --- email screening ---------------------------------------------------------------------------------------------------

def screen(email_id: int):
    m = inbox.load(email_id)
    if any(s["level"] == "critical" for s in m["signals"]):
        _hold(email_id, None)  # held at once; the agent's opinion below is only extra information for the person
        try:
            opinion = agents.security_agent(m, m["signals"], email_id).model_dump()
            q("update emails set opinion=%s where id=%s", [Jsonb(opinion), email_id])
        except Exception:
            pass
        return
    opinion = agents.security_agent(m, m["signals"], email_id).model_dump()
    if opinion["verdict"] != "legitimate" or phishing.must_hold(m["signals"]):
        return _hold(email_id, opinion)
    q("update emails set verdict='clear', opinion=%s, checked_at=now() where id=%s", [Jsonb(opinion), email_id])
    audit("Security agent", "Email cleared", email=email_id, detail={"why": opinion["why"]})
    accept(email_id)


def _hold(email_id: int, opinion: dict | None, extra: dict | None = None):
    m = must("select * from emails where id=%s", [email_id])
    signals = m["signals"] + ([extra] if extra else [])
    points = max(phishing.score(signals), {"phishing": 90, "suspicious": 60}.get((opinion or {}).get("verdict", ""), 0))
    q("update emails set verdict='held', opinion=%s, signals=%s, score=%s, checked_at=now() where id=%s", [Jsonb(opinion) if opinion else None, Jsonb(signals), points, email_id])
    reasons = [s["title"] for s in signals if s["level"] in ("critical", "high")] or [f"Security agent: {(opinion or {}).get('verdict')}"]
    audit("System" if extra or not opinion else "Security agent", "Email held", email=email_id, detail={"reasons": reasons})


def accept(email_id: int, actor: Any = "System"):
    """An email that passed (or that a person released) becomes a submission, or joins the one it answers."""
    m = inbox.load(email_id)
    parsed = [(f, docs.parse(f["content"], f["mime"])) for f in m["files"]]
    thread = inbox.find_thread(m["subject"])
    joins = thread and phishing.same_sender(thread["broker_email"], m["from_addr"]) and thread["status"] not in ("quoted", "declined", "closed")
    guide = must("select max(version) v from guide_versions")["v"]
    with tx() as c:
        if thread and joins:
            sid = thread["id"]
            q("update submissions set round=round+1, stage='read', status='preparing', attempts=0, lease_until=null, guide_version=%s where id=%s", [guide, sid], c)
            q("update broker_requests set status='replied' where submission_id=%s and status='sent'", [sid], c)
        else:
            n = must("select nextval(pg_get_serial_sequence('submissions','id')) n", [], c)["n"]
            sid = must("""insert into submissions(id,ref,email_id,broker_name,broker_email,guide_version,received_at,sample_key) values (%s,%s,%s,%s,%s,%s,%s,%s) returning id""",
                       [n, f"{edition.ref_prefix()}-{1000 + n}", email_id, m["from_name"], m["from_addr"], guide, m["received_at"], m["sample_key"]], c)["id"]
        q("update emails set submission_id=%s where id=%s", [sid, email_id], c)
        for f, p in parsed:
            q("update documents set submission_id=%s, readable=%s, flags=%s where id=%s", [sid, p["readable"], Jsonb(p["flags"]), f["id"]], c)
            for pg in p["pages"]:
                q("insert into document_pages(document_id,page,label,text,cells) values (%s,%s,%s,%s,%s) on conflict do nothing",
                  [f["id"], pg["page"], pg["label"], pg["text"].replace("\x00", ""), Jsonb(pg["cells"]) if pg.get("cells") else None], c)
        audit(actor, "Reply added to submission" if joins else "Submission opened", submission=sid, email=email_id, detail={"files": len(parsed)}, c=c)
    return sid


# --- what the agents work from -----------------------------------------------------------------------------------------

def case_files(sid: int, content: bool = False) -> list[dict]:
    files = []
    for n, d in enumerate(q(f"select id,filename,mime,kind,readable,flags,email_id,size,sha256{',content' if content else ''} from documents where submission_id=%s order by id", [sid]), 1):
        hidden = [f["quote"] for f in d["flags"] if f["quote"]]
        pages = q("select page,label,text from document_pages where document_id=%s order by page", [d["id"]])
        files.append({**d, "n": n, "pages": [{**p, "text": docs.mask(_join_hidden(p["text"], hidden), hidden)} for p in pages]})
    return files


def _join_hidden(text: str, hidden: list[str]) -> str:
    """Hidden text can run over several lines. Put it back on one line so all of it is removed."""
    import re
    for h in hidden:
        text = re.sub(r"\s+".join(map(re.escape, h.split())), lambda _: h, text)
    return text


def case_email(sid: int) -> str:
    parts = []
    for m in q("select * from emails where submission_id=%s order by id", [sid]):
        body = m["body"].strip() or phishing.html_to_text(m["html"])
        parts.append(f"From: {m['from_name']} <{m['from_addr']}>\nReceived: {m['received_at']:%Y-%m-%d}\nSubject: {m['subject']}\n\n{body}")
    return docs.mask("\n\n--- next email ---\n\n".join(parts))[:40_000]


def values_of(sid: int) -> dict[str, dict]:
    return {v["field"]: v for v in q("select * from extracted_values where submission_id=%s and current order by id", [sid])}


UNNAMED = ("Reading…", "Name not found")


def similar(sid: int) -> list[dict]:
    """Every other submission for the same business: matched by tax ID first, then name, then address."""
    subs = {s["id"]: s for s in q("""select s.id,s.ref,s.insured,s.broker_name,s.broker_email,s.status,s.stage,s.round,s.received_at,s.effective,s.tiv,
        (select value from extracted_values v where v.submission_id=s.id and v.field='tax_id' and v.current order by v.id desc limit 1) tax_id, d.outcome, d.reason
        from submissions s left join lateral (select outcome,reason from decisions where submission_id=s.id order by id desc limit 1) d on true order by s.id""")}
    places: dict[int, set[str]] = {}
    for l in q("select l.submission_id, l.address from locations l join submissions s on s.id=l.submission_id and s.round=l.round where l.address is not null"):
        places.setdefault(l["submission_id"], set()).add(address_key(l["address"]))
    me = subs.pop(sid)
    out = []
    for s in subs.values():
        if s["insured"] == UNNAMED[0]:
            continue
        a, b = tax_key(me["tax_id"]), tax_key(s["tax_id"])
        same_name = me["insured"] not in UNNAMED and name_key(s["insured"]) == name_key(me["insured"]) != ""
        if a and a == b:
            why, sure = "same tax ID", True
        elif same_name:
            why, sure = ("same name, but a different tax ID", False) if a and b else ("same name", True)
        elif places.get(sid, set()) & places.get(s["id"], set()) - {""}:
            why, sure = "same address, different name", False
        else:
            continue
        s["other_broker"] = not phishing.same_sender(s["broker_email"], me["broker_email"])
        s["outcome"] = {"quoted": "approved to quote", "declined": "declined"}.get(s["status"])
        out.append({**s, "why": why, "sure": sure, "relation": relate(me, s)})
    return out


OPEN = ("assistant", "waiting_broker", "underwriter", "referred")


def recheck_linked(sid: int):
    """A new or corrected submission can change what is true about others: pause them too, or lift a pause that no longer applies."""
    ref = must("select ref from submissions where id=%s", [sid])["ref"]
    ids = {s["id"] for s in similar(sid) if s["status"] in OPEN}
    ids |= {r["submission_id"] for r in q("""select f.submission_id from findings f join submissions s on s.id=f.submission_id and s.round=f.round
        where f.source='rule' and f.kind in ('duplicate','history') and f.resolved_at is null and f.title like %s and s.status = any(%s)""", [f"% {ref}", list(OPEN)])}
    for i in ids - {sid}:
        recheck(i)


def unopened_links(sid: int) -> list[str]:
    """File-sharing links in the emails, unless files arrived in a later message."""
    services: list[str] = []
    for m in q("select e.id, e.body, e.html, exists(select 1 from documents d where d.email_id=e.id) files from emails e where e.submission_id=%s order by e.id", [sid]):
        found = phishing.shared_files(m["body"], m["html"])
        services = found or ([] if m["files"] else services)
    return services


def rules_for(sid: int) -> tuple[list[dict], list[str], dict]:
    s = must("select * from submissions where id=%s", [sid])
    values = {k: v["value"] for k, v in values_of(sid).items()}
    locs, claims = _table("locations", sid, s["round"]), _table("claims", sid, s["round"])
    files = case_files(sid)
    guide = must("select * from guide_versions where version=%s", [s["guide_version"]])
    top = must("select max(tiv_limit) m from users where role='underwriter' and active")["m"]
    text = case_email(sid) + "\n" + "\n".join(p["text"] for f in files for p in f["pages"])
    found = check_rules(values, locs, claims, {f["kind"] for f in files}, s["received_at"].date(), guide["rules"], top, text,
                        similar(sid), [f["filename"] for f in files if f["readable"] == "none"], unopened_links(sid))
    if edition.full():
        received = s["received_at"].date()
        found += more_rules(values, locs, claims, received, guide["rules"]) + against_history(values, claims, history.for_rules(sid), received)
    return found, allowed_outcomes(found), {"total_insured_value": total_value(values, locs), "schedule_total": schedule_total(locs), "claims": len(claims), "claims_cost": incurred(claims)}


def clauses_of(s: dict) -> list[dict]:
    """The guide this submission is judged by. In the full version the agents get only the types of business that could apply."""
    clauses = must("select clauses from guide_versions where version=%s", [s["guide_version"]])["clauses"]
    if not edition.full():
        return clauses
    return relevant(clauses, classify({k: v["value"] for k, v in values_of(s["id"]).items()}, _table("locations", s["id"], s["round"])))


def _table(name: str, sid: int, round: int) -> list[dict]:
    return q(f"select * from {name} where submission_id=%s and round=%s order by id", [sid, round])


def record_for(sid: int, round: int) -> dict:
    doc_no = {f["id"]: f["n"] for f in case_files(sid)}
    def slim(r, keys):
        return {**{k: r[k] for k in keys}, "source": f"document {doc_no.get(r['document_id'], 0)}, page {r['page']}", "check": r["check_result"]}
    return {
        "values": {k: {"value": v["value"], "check": v["check_result"], **({"note": v["note"]} if v["note"] else {})} for k, v in values_of(sid).items()},
        "locations": [slim(l, ("n", "address", "state", "construction", "year_built", "occupancy", "sprinklered", "building_value", "contents_value")) | {"business_income_or_other_value": l["other_value"]} for l in _table("locations", sid, round)],
        "claims": [slim(c, ("loss_date", "line", "description", "paid", "reserved", "status")) for c in _table("claims", sid, round)],
    }


def recheck(sid: int):
    """Run the coded rules again after anything changes. Findings a person already settled stay settled."""
    s = must("select * from submissions where id=%s", [sid])
    found, _, totals = rules_for(sid)
    with tx() as c:
        settled = {f["title"] for f in q("select title from findings where submission_id=%s and round=%s and source='rule' and resolved_at is not null", [sid, s["round"]], c)}
        q("delete from findings where submission_id=%s and round=%s and source='rule' and resolved_at is null", [sid, s["round"]], c)
        for f in found:
            if f["title"] not in settled:
                _finding(c, sid, s["round"], "rule", f)
        q("update submissions set tiv=%s where id=%s", [totals["total_insured_value"], sid], c)


def _finding(c, sid: int, round: int, source: str, f: dict, evidence: list | None = None):
    q("insert into findings(submission_id,round,source,severity,kind,title,detail,clause,evidence) values (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
      [sid, round, source, f["severity"], f["kind"], f["title"][:160], f["detail"], f.get("clause"), Jsonb(evidence or [])], c)


# --- the stages --------------------------------------------------------------------------------------------------------

def read(sid: int):
    s = must("select * from submissions where id=%s", [sid])
    files, email = case_files(sid, content=True), case_email(sid)
    d = agents.reader_agent(files, email, sid, s["round"])
    ids = {f["n"]: f["id"] for f in files}
    with tx() as c:
        keep = {r["field"] for r in q("select field from extracted_values where submission_id=%s and current and check_result='person'", [sid], c)}
        q("update extracted_values set current=false where submission_id=%s and current and check_result<>'person'", [sid], c)
        for v in d.values:
            if v.field not in keep:
                keep.add(v.field)
                q("insert into extracted_values(submission_id,round,field,value,document_id,page,quote,check_result) values (%s,%s,%s,%s,%s,%s,%s,%s)",
                  [sid, s["round"], v.field, v.value.strip(), ids.get(v.document), v.page, v.quote, agents.value_check(files, email, v)], c)
        for g in d.not_found:
            if g.field not in keep:
                keep.add(g.field)
                q("insert into extracted_values(submission_id,round,field,check_result,note) values (%s,%s,%s,'missing',%s)", [sid, s["round"], g.field, g.why], c)
        for table in ("locations", "claims"):
            q(f"delete from {table} where submission_id=%s and round=%s", [sid, s["round"]], c)
        for i, l in enumerate(d.locations, 1):
            q("""insert into locations(submission_id,round,n,address,state,construction,year_built,occupancy,sprinklered,building_value,contents_value,other_value,document_id,page,quote,check_result)
                values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""", [sid, s["round"], i, l.address, l.state, l.construction, l.year_built, l.occupancy, l.sprinklered, l.building_value, l.contents_value, l.other_value,
                 ids.get(l.document), l.page, l.quote, agents.check_source(files, email, l, [l.building_value, l.contents_value, l.other_value])], c)
        for x in d.claims:
            q("insert into claims(submission_id,round,loss_date,line,description,paid,reserved,status,document_id,page,quote,check_result) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
              [sid, s["round"], x.loss_date, x.line, x.description, x.paid, x.reserved, x.status, ids.get(x.document), x.page, x.quote, agents.check_source(files, email, x, [x.paid, x.reserved])], c)
        for k in d.documents:
            if k.document in ids:
                q("update documents set kind=%s where id=%s", [k.kind, ids[k.document]], c)
        got = {r["field"]: r["value"] for r in q("select field,value from extracted_values where submission_id=%s and current", [sid], c)}
        q("update submissions set insured=%s, state=%s, need_by=%s, effective=%s, stage='analyse' where id=%s", [got.get("insured_name") or UNNAMED[1], got.get("state"), _date(got.get("need_by")), _date(got.get("effective_date")), sid], c)
        checks = q("select check_result, count(*) n from extracted_values where submission_id=%s and current group by 1", [sid], c)
        audit("Reader agent", "Documents read", submission=sid, detail={r["check_result"]: r["n"] for r in checks} | {"locations": len(d.locations), "claims": len(d.claims)}, c=c)
    history.link(sid)
    recheck(sid)
    recheck_linked(sid)


def _date(s) -> date | None:
    try:
        return date.fromisoformat(str(s))
    except ValueError:
        return None


def _analyse(sid: int, earlier: tuple[dict, str] | None = None) -> agents.Analysis:
    s = must("select * from submissions where id=%s", [sid])
    found, allowed, totals = rules_for(sid)
    files, email = case_files(sid, content=True), case_email(sid)
    clauses = clauses_of(s)
    tools = {"rules": lambda: {"findings": found, "allowed": allowed, "totals": totals}, "policies": policy.look_up, "tells": lambda text: history.tells(sid, text), "similar": lambda: [{k: str(v) if hasattr(v, "isoformat") else v for k, v in x.items() if k not in ("id", "stage", "round", "tax_id")} for x in similar(sid)] or "None found."}
    a, overruled = agents.analyst_agent(files, email, record_for(sid, s["round"]), clauses, tools, sid, s["round"], earlier)
    ids = {f["n"]: f["id"] for f in files}

    def point(p) -> dict:
        return {"text": p.text, "clause": p.clause, "document_id": ids.get(p.document or 0), "page": p.page, "quote": p.quote, "email": p.document == 0,
                "check": agents.check_source(files, email, p) if p.quote and p.document is not None else "none"}
    with tx() as c:
        q("delete from findings where submission_id=%s and round=%s and source in ('analyst','security') and resolved_at is null", [sid, s["round"]], c)
        for f in files:
            for flag in f["flags"]:
                if flag["type"] != "unreadable":
                    _finding(c, sid, s["round"], "security", {"severity": "stop", "kind": "security", "title": "Hidden instructions in a document" if flag["type"] == "instructions" else "Hidden text in a document",
                             "detail": f"{f['filename']}, page {flag['page']}. {flag['note']}. It was removed before the agents read the file. Ask the broker where the file came from."},
                             [{"text": flag["quote"], "document_id": f["id"], "page": flag["page"], "quote": flag["quote"], "check": "verified"}])
        for f in a.findings:
            if f.kind == "duplicate" and similar(sid):  # the coded rule raises this one, and lifts it when a person chooses
                continue
            _finding(c, sid, s["round"], "analyst", {**f.model_dump(), "detail": f.text}, [point(f)] if f.quote else [])
        q("insert into recommendations(submission_id,round,outcome,summary,reasons_for,reasons_against,revised,guide_version,analysis) values (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
          [sid, s["round"], a.outcome, a.summary, Jsonb([point(p) for p in a.reasons_for]), Jsonb([point(p) for p in a.reasons_against]), bool(earlier), s["guide_version"],
           Jsonb({**a.model_dump(), "overruled_by_code": overruled, "allowed": allowed})], c)
        q("update broker_requests set status='dropped' where submission_id=%s and status='draft'", [sid], c)
        if a.broker_request:
            subject = f"[{s['ref']}] {a.broker_request.subject}"
            q("insert into broker_requests(submission_id,round,draft_subject,draft_body) values (%s,%s,%s,%s)", [sid, s["round"], subject, a.broker_request.body], c)
        audit("Analyst agent", "Recommendation revised" if earlier else "Recommendation made", submission=sid, detail={"outcome": a.outcome, "overruled_by_code": overruled}, c=c)
    return a


def analyse(sid: int):
    _analyse(sid)
    q("update submissions set stage='review' where id=%s", [sid])


def review(sid: int):
    s = must("select * from submissions where id=%s", [sid])
    files, email = case_files(sid, content=True), case_email(sid)
    rec = must("select * from recommendations where submission_id=%s order by id desc limit 1", [sid])
    clauses = clauses_of(s)
    found, _, _ = rules_for(sid)
    r = agents.reviewer_agent(files, email, record_for(sid, s["round"]), rec["analysis"], [{k: f[k] for k in ("title", "detail", "clause")} for f in found], clauses, sid, s["round"])
    ids = {f["n"]: f["id"] for f in files}
    with tx() as c:
        q("delete from findings where submission_id=%s and round=%s and source='reviewer' and resolved_at is null", [sid, s["round"]], c)
        for x in r.challenges:
            ev = [{"text": x.quote, "document_id": ids.get(x.document or 0), "page": x.page, "quote": x.quote, "check": agents.check_source(files, email, x)}] if x.quote and x.document is not None else []
            _finding(c, sid, s["round"], "reviewer", {**x.model_dump(), "kind": "other"}, ev)
        audit("Reviewer agent", "Agreed" if r.verdict == "agree" else "Challenged the recommendation", submission=sid, detail={"note": r.note}, c=c)
    if r.verdict == "challenge" and not rec["revised"]:
        again = _analyse(sid, (rec["analysis"], r.note + "\n" + "\n".join(f"- {x.title}: {x.detail}" for x in r.challenges)))
        if again.outcome != rec["outcome"]:  # a complaint about the first outcome has been dealt with. The note and the run keep it on record
            q("delete from findings where submission_id=%s and round=%s and source='reviewer' and resolved_at is null and title = any(%s)", [sid, s["round"], [x.title[:160] for x in r.challenges if x.about == "recommendation"]])
    recheck(sid)  # another submission for the same business may have arrived while the agents were working
    q("update recommendations set review_note=%s where id=(select max(id) from recommendations where submission_id=%s)", [r.note, sid])
    q("update submissions set stage='done', status='assistant', prepared_at=now(), last_error=null where id=%s", [sid])
    audit("System", "Ready for an underwriting assistant", submission=sid, detail={"tiv": money(must("select tiv from submissions where id=%s", [sid])["tiv"])})
