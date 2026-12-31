"""Web pages and routes. Pages are plain HTML from templates; the work happens in pipeline.py and actions.py."""
import csv
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import time
from base64 import b64decode, b64encode
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Any
from uuid import uuid4

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import actions, agents, history, inbox, logins, phishing, pipeline, policy_system
from . import documents as docs
from .actions import NotAllowed
from .db import audit, must, one, q, setting, set_setting
from .guide import CLASSES, LABELS, SECTIONS, STANCE, money, stance
from .rules import loc_value

HERE = Path(__file__).parent
app = FastAPI(title="Tarnfield submissions", docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(policy_system.router)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=HERE / "templates")
Text = Annotated[str, Form()]
SECURE = bool(os.environ.get("VERCEL"))

STATUS = {"preparing": "Agents reading", "assistant": "With assistant", "waiting_broker": "Waiting for broker", "underwriter": "With underwriter", "referred": "With higher authority", "quoted": "Approved to quote", "declined": "Declined", "closed": "Closed, another one kept"}
OUTCOME = {"quote": "Quote", "decline": "Decline", "refer": "Refer", "ask_broker": "Ask the broker", "return": "Return to assistant"}
ROLE = {"assistant": "Underwriting assistant", "underwriter": "Underwriter", "authority": "Higher authority", "super": "Super user"}
CHECK = {"verified": "Matches the document", "image": "Scan: compare by eye", "unverified": "Not matched: check it", "missing": "Not found", "person": "Corrected by a person"}
KIND = {"application": "Application", "schedule": "Schedule of values", "loss_runs": "Loss runs", "other": "Other"}
STAGE = {"read": "Reader is reading the documents", "analyse": "Analyst is checking it against the guide", "review": "Reviewer is testing the analysis", "done": "Finished", "failed": "Stopped early"}


# --- helpers for templates ---------------------------------------------------------------------------------------------

def ago(t) -> str:
    if not t:
        return ""
    s = (datetime.now(timezone.utc) - t).total_seconds()
    return "just now" if s < 60 else f"{int(s // 60)} min ago" if s < 3600 else f"{int(s // 3600)} h ago" if s < 172800 else f"{int(s // 86400)} days ago"


def show(field: str, value) -> str:
    if value in (None, ""):
        return ""
    return money(float(value)) if field in agents.MONEY and re.fullmatch(r"\d+(\.\d+)?", str(value)) else str(value)


templates.env.globals.update(SECTIONS=SECTIONS, STANCE=STANCE, STATUS=STATUS, OUTCOME=OUTCOME, ROLE=ROLE, CHECK=CHECK, KIND=KIND, STAGE=STAGE, FIELDS={**agents.FIELDS, "total_insured_value": "Total insured value used for authority"}, loc_value=loc_value)
templates.env.filters.update(ago=ago, money=money, show=show, pretty=lambda v: json.dumps(v, indent=2, default=str, ensure_ascii=False),
                             when=lambda t: t.strftime("%-d %b %Y, %H:%M UTC") if t else "", iso=lambda s: datetime.fromisoformat(s).strftime("%-d %b %Y, %H:%M UTC") if s else "")


# --- sign-in -----------------------------------------------------------------------------------------------------------

COOKIE = "tarnfield_session_full"


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def current(request: Request) -> dict | None:
    token = request.cookies.get(COOKIE)
    return one("select u.*, s.flash from sessions s join users u on u.id=s.user_id where s.token_hash=%s and s.expires_at > now() and u.active", [_hash(token)]) if token else None


class SignIn(Exception):
    pass


def person(request: Request) -> dict:
    user = current(request)
    if not user:
        raise SignIn
    request.state.user = user
    return user


Person = Annotated[dict, Depends(person)]


def role(*roles: str):
    def check(user: Person) -> dict:
        if user["role"] not in roles:
            raise HTTPException(403, "This page is not part of your role.")
        return user
    return Depends(check)


def page(request: Request, name: str, user: dict | None = None, **ctx) -> HTMLResponse:
    flash = (user or {}).get("flash")
    if flash:
        q("update sessions set flash='' where token_hash=%s", [_hash(request.cookies[COOKIE])])
    held = must("select count(*) n from emails where verdict='held'")["n"] if user and user["role"] in ("assistant", "super") else 0
    return templates.TemplateResponse(request, name, {"user": user, "flash": flash, "held_count": held, "path": request.url.path, **ctx})


def flash(request: Request, text: str):
    q("update sessions set flash=%s where token_hash=%s", [text, _hash(request.cookies.get(COOKIE, ""))])


def go(url: str) -> RedirectResponse:
    return RedirectResponse(url, 303)


@app.exception_handler(SignIn)
def _sign_in(request: Request, _):
    return JSONResponse({"error": "Sign in first"}, 401) if request.url.path.startswith("/api/") else go("/")


@app.exception_handler(NotAllowed)
def _not_allowed(request: Request, e: NotAllowed):
    flash(request, "!" + str(e))
    back = request.headers.get("referer", "")
    same = back.split("/")[2:3] == [request.headers.get("host")]
    return RedirectResponse("/" + "/".join(back.split("/")[3:]), 303) if same else go("/work")


@app.exception_handler(LookupError)
def _missing(request: Request, _):
    return templates.TemplateResponse(request, "error.html", {"user": None, "title": "Not found", "text": "There is nothing at this address. It may have been cleared by a demo reset."}, 404)


@app.exception_handler(StarletteHTTPException)
def _http_error(request: Request, e: StarletteHTTPException):
    if request.url.path.startswith("/api/"):
        return JSONResponse({"error": e.detail}, e.status_code)
    text = "There is nothing at this address." if e.status_code == 404 else str(e.detail)
    return templates.TemplateResponse(request, "error.html", {"user": None, "title": "Not found" if e.status_code == 404 else "Not available", "text": text}, e.status_code)


@app.exception_handler(RuntimeError)
def _setup_error(request: Request, e: RuntimeError):
    if "DATABASE_URL" not in str(e):
        raise e
    return templates.TemplateResponse(request, "error.html", {"user": None, "title": "Almost there", "text": str(e)}, 503)


@app.exception_handler(Exception)
def _broke(request: Request, e: Exception):
    """The full error goes to the server log. The page shows only what kind it was, never values or addresses."""
    if request.url.path.startswith("/api/"):
        return JSONResponse({"error": f"Something went wrong ({type(e).__name__})."}, 500)
    detail = getattr(getattr(e, "diag", None), "message_primary", None)
    return templates.TemplateResponse(request, "error.html", {"user": None, "title": "Something went wrong", "text": f"Nothing was saved from that step. Try again in a moment. ({type(e).__name__}{': ' + detail if detail else ''})"}, 500)


@app.middleware("http")
async def headers(request: Request, call_next):
    if request.method == "POST" and not request.url.path.startswith("/api/inbound"):
        origin = request.headers.get("origin")
        if origin and origin.split("//")[-1] != request.headers.get("host"):
            return JSONResponse({"error": "Request came from another site"}, 403)
    r = await call_next(request)
    r.headers.setdefault("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["Referrer-Policy"] = "same-origin"
    if not request.url.path.startswith(("/static", "/page/")):
        r.headers["Cache-Control"] = "no-store"
    return r


@app.get("/")
def home(request: Request):
    if current(request):
        return go("/work")
    return templates.TemplateResponse(request, "signin.html", {"user": None})


def _new_session(user: dict) -> str:
    token = secrets.token_urlsafe(32)
    q("insert into sessions(token_hash,user_id,expires_at) values (%s,%s,%s)", [_hash(token), user["id"], datetime.now(timezone.utc) + timedelta(hours=12)])
    audit(user, "Signed in")
    return token


def _signed_in(token: str) -> RedirectResponse:
    r = go("/work")
    r.set_cookie(COOKIE, token, max_age=43200, httponly=True, samesite="lax", secure=SECURE)
    return r


@app.post("/signin")
def signin(request: Request, email: Text, password: Text):
    # On Vercel this header is set by the platform, so a visitor cannot choose its value.
    ip = request.headers.get("x-real-ip") or (request.client.host if request.client else "")
    user, why = logins.check(email, password, ip)
    if not user:
        return templates.TemplateResponse(request, "signin.html", {"user": None, "why": why, "email": email}, 401)
    old = request.cookies.get(COOKIE)
    if old:
        q("delete from sessions where token_hash=%s", [_hash(old)])
    token = _new_session(user)
    return _signed_in(token)


@app.post("/signout")
def signout(request: Request):
    if request.cookies.get(COOKIE):
        q("delete from sessions where token_hash=%s", [_hash(request.cookies[COOKIE])])
    r = go("/")
    r.delete_cookie(COOKIE)
    return r


# --- queues ------------------------------------------------------------------------------------------------------------

QUEUE = """select s.*, s.effective - current_date starts_in, u.name owner, r.outcome recommended, r.summary,
    (select count(*) from findings f where f.submission_id=s.id and f.round=s.round and f.severity='stop' and f.resolved_at is null) stops,
    (select count(*) from findings f where f.submission_id=s.id and f.round=s.round and f.severity='check' and f.resolved_at is null) checks,
    (select d.outcome from decisions d where d.submission_id=s.id order by d.id desc limit 1) decided,
    (select d.created_at from decisions d where d.submission_id=s.id order by d.id desc limit 1) decided_at
  from submissions s left join users u on u.id=s.owner_id
  left join lateral (select outcome,summary from recommendations where submission_id=s.id order by id desc limit 1) r on true"""


def queue(where: str, params: list = [], order: str = "least(s.need_by, s.effective) nulls last, s.received_at") -> list[dict]:
    return q(f"{QUEUE} where {where} order by {order} limit 100", params)


@app.get("/work")
def work(request: Request, user: Person):
    recent = "s.id desc"
    if user["role"] == "assistant":
        groups = [("Ready for you", "The agents have read these. Soonest answer first, or cover start if the broker gave no date. Check, then pass on or ask the broker.", queue("s.status='assistant'")),
                  ("Agents are reading", "", queue("s.status='preparing'")),
                  ("Waiting for the broker", "A reply is added to the submission by itself.", queue("s.status='waiting_broker'")),
                  ("Passed on or closed", "", queue("s.status in ('underwriter','referred','quoted','declined','closed')", order=recent)[:10])]
    elif user["role"] == "underwriter":
        groups = [("For your decision", f"Your limit is {money(user['tiv_limit'])} of total insured value. Above it, refer.", queue("s.status='underwriter' and s.owner_id=%s", [user["id"]])),
                  ("You decided", "", queue("s.status<>'underwriter' and exists (select 1 from decisions d where d.submission_id=s.id and d.user_id=%s)", [user["id"]], recent)[:15])]
    elif user["role"] == "authority":
        groups = [("Referred to you", "Above an underwriter's limit, or sent up for judgement.", queue("s.status='referred'")),
                  ("With underwriters", "", queue("s.status='underwriter'")),
                  ("Decided", "", queue("s.status in ('quoted','declined')", order=recent)[:15])]
    else:
        groups = [("Every submission", "You can see everything here. Super users cannot decide submissions.", queue("true", order=recent))]
    return page(request, "work.html", user, groups=groups, address=inbox.address(), health=health() if user["role"] == "super" else None)


def health() -> list[dict]:
    checked = setting("inbox_checked") or {}
    paused = setting("paused")
    is_paused = paused and datetime.fromisoformat(paused["until"]) > datetime.now(timezone.utc)
    runs = must("select count(*) n from agent_runs where status<>'failed' and started_at > now() - interval '24 hours'")["n"]
    return [
        {"name": "Agents", "ok": agents.ready() and not is_paused, "text": paused["why"] if is_paused else f"Gemini connected. {runs} of {agents.DAILY_RUN_CAP} runs used in 24 hours." if agents.ready() else "No Gemini key. Add GOOGLE_GENERATIVE_AI_API_KEY."},
        {"name": "Inbox", "ok": bool(inbox.key()) and checked.get("ok", True), "text": "No email service. Add RESEND_API_KEY. Uploads and samples still work." if not inbox.key() else checked.get("why") or f"Connected. {inbox.address() or 'Address not entered yet: add it under Admin.'}"},
        {"name": "Policy system", "ok": not q("select 1 from submissions where policy_sync->>'ok'='false' limit 1"), "text": "Stand-in connected over its API."},
    ]


# --- one submission ----------------------------------------------------------------------------------------------------

def case(ref: str) -> dict:
    s = must("select s.*, u.name owner from submissions s left join users u on u.id=s.owner_id where ref=%s", [ref])
    sid = s["id"]
    who = {u["id"]: u["name"] for u in q("select id,name from users")}
    values = pipeline.values_of(sid)
    docs_ = q("select id,filename,mime,kind,readable,flags,size,sha256 from documents where submission_id=%s order by id", [sid])
    guide = must("select * from guide_versions where version=%s", [s["guide_version"]])
    return {
        "s": s, "who": who, "values": values, "docs": docs_, "doc": {d["id"]: d for d in docs_}, "guide": guide, "clauses": {c["id"]: c for c in guide["clauses"]},
        "locations": q("select * from locations where submission_id=%s and round=%s order by n", [sid, s["round"]]),
        "claims": q("select * from claims where submission_id=%s and round=%s order by id", [sid, s["round"]]),
        "findings": q("select * from findings where submission_id=%s and round=%s order by resolved_at is not null, array_position(array['stop','check','note'],severity), id", [sid, s["round"]]),
        "rec": one("select * from recommendations where submission_id=%s order by id desc limit 1", [sid]),
        "first_rec": one("select * from recommendations where submission_id=%s and round=%s order by id limit 1", [sid, s["round"]]),
        "requests": q("select * from broker_requests where submission_id=%s order by id", [sid]),
        "decisions": q("select d.*, u.name from decisions d join users u on u.id=d.user_id where submission_id=%s order by d.id", [sid]),
        "events": q("select * from audit_events where submission_id=%s or (email_id in (select id from emails where submission_id=%s)) order by id", [sid, sid]),
        "emails": q("select * from emails where submission_id=%s order by id", [sid]),
        "runs": q("select * from agent_runs where submission_id=%s or (email_id in (select id from emails where submission_id=%s)) order by id", [sid, sid]),
        "changed_since": must("select exists(select 1 from extracted_values v where v.submission_id=%s and v.check_result='person' and v.created_at > coalesce((select max(created_at) from recommendations where submission_id=%s), now())) x", [sid, sid])["x"],
    }


@app.get("/s/{ref}")
def submission(request: Request, ref: str, user: Person):
    c = case(ref)
    uws = q("select * from users where role='underwriter' and active order by tiv_limit")
    fit = next((u["id"] for u in uws if c["s"]["tiv"] is not None and u["tiv_limit"] >= c["s"]["tiv"]), uws[-1]["id"] if uws else None)
    s = c["s"]
    can = {"assistant": user["role"] == "assistant" and s["status"] in ("assistant", "waiting_broker"),
           "decide": (user["role"] == "underwriter" and s["status"] == "underwriter" and s["owner_id"] == user["id"]) or (user["role"] == "authority" and s["status"] == "referred")}
    can["choose"] = can["assistant"] or can["decide"]
    over = user["role"] == "underwriter" and user["tiv_limit"] is not None and (s["tiv"] is None or s["tiv"] > user["tiv_limit"])
    extra = {"business": one("select * from businesses where id=%s", [s["business_id"]]), "maybe": history.maybe(s["id"])}
    same, links = same_business(c), pipeline.unopened_links(s["id"])
    stops = [f for f in c["findings"] if f["severity"] == "stop" and not f["resolved_at"]]
    draft = next((r for r in reversed(c["requests"]) if r["status"] == "draft"), None)
    step = next_step(user, c, can, over, same, links, stops, draft)
    return page(request, "case.html", user, **c, **extra, underwriters=uws, fit=fit, can=can, over=over, same=same, links=links, stops=stops, draft=draft, next=step)


MEANS = {"quote": "The agents suggest Quote: it fits the guide.", "refer": "The agents suggest Refer: someone more senior may need to look at it.",
         "decline": "The agents suggest Decline: it looks outside what we write.", "ask_broker": "The agents suggest asking the broker first."}


def next_step(user: dict, c: dict, can: dict, over: bool, same: list, links: list, stops: list, draft: dict | None) -> dict | None:
    """What this person should do now, in one line, shown at the top of the page. It suggests; the person still chooses."""
    s, rec = c["s"], c["rec"]
    suggest = MEANS[rec["outcome"]] if rec and s["stage"] != "failed" else ""
    points = f"{len(stops)} open point{'' if len(stops) == 1 else 's'}"
    two = any(r["relation"] == "duplicate" and r["sure"] and r["status"] != "preparing" for r in same)
    if can["choose"]:
        actions_ = [("decide", "Record your decision")] if can["decide"] else [("ask", "Ask the broker"), ("pass", "Pass to an underwriter"), ("files", "Add files")]
        if s["status"] == "waiting_broker":
            actions_ = actions_[1:]
        if two:
            text, why, main = "Next: choose which submission to work with", "Two brokers sent this business. Both files are paused until you choose.", "choose"
        elif can["decide"]:
            main = "decide"
            if over:
                text, why = "Next: refer it to higher authority, or return it", "It is above your limit, so you cannot approve or decline it."
            elif stops:
                text, why = f"Next: settle {points}, then decide", "You can decline, refer or return it without settling them." if user["role"] == "underwriter" else "You can decline or return it without settling them."
            else:
                text, why = "Next: make your decision", suggest if user["role"] == "underwriter" else "An underwriter referred this to you. Their reason is below."
        elif s["status"] == "waiting_broker":
            text, why, main = "Next: wait for the broker's reply", "The agents read it when it arrives. If the files reached you another way, add them.", None
        elif links:
            text, why, main = "Next: add the files the broker shared", f"Shared on {', '.join(links)}, not received yet.", "files"
        elif s["stage"] == "failed" or not rec:
            text, why, main = "Next: read the documents yourself", "The agents could not finish. You can also run them again.", None
        elif rec["outcome"] == "ask_broker":
            text, why, main = "Next: ask the broker", "The message is drafted. Nothing is sent until you approve it." if draft else "Something is missing or does not add up.", "ask"
        else:
            text, why, main = "Next: pass it to an underwriter", f"{suggest} An underwriter decides.", "pass"
        return {"text": text, "why": why, "main": main, "actions": actions_}
    wait = {"assistant": "An assistant is getting this ready", "waiting_broker": "Waiting for the broker's reply", "underwriter": f"{s['owner']} is deciding", "referred": "A higher authority is deciding"}.get(s["status"])
    return {"text": wait, "why": "Nothing for you to do here now.", "main": None, "actions": []} if wait else None


def same_business(c: dict) -> list[dict]:
    """This submission and every other one for the same business, side by side."""
    others = pipeline.similar(c["s"]["id"])
    if not others:
        return []
    rows = [{**c["s"], "relation": "this", "why": "", "sure": True}, *others]
    for r in rows:
        r["claims"] = must("select count(*) n from claims where submission_id=%s and round=%s", [r["id"], r["round"]])["n"]
        r["open"] = [f["title"] for f in q("select title from findings where submission_id=%s and round=%s and severity='stop' and kind<>'duplicate' and resolved_at is null order by id", [r["id"], r["round"]])]
        r["has_loss_runs"] = bool(q("select 1 from documents where submission_id=%s and kind='loss_runs' limit 1", [r["id"]]))
    return rows


@app.get("/s/{ref}/record")
def record(request: Request, ref: str, user: Person):
    return page(request, "record.html", user, **case(ref))


@app.get("/s/{ref}/record.json")
def record_json(ref: str, user: Person):
    c = case(ref)
    for k in ("who", "doc", "clauses", "first_rec", "changed_since"):
        c.pop(k)
    audit(user, "Record exported", submission=c["s"]["id"])
    return Response(json.dumps(c, indent=2, default=str, ensure_ascii=False), media_type="application/json", headers={"Content-Disposition": f'attachment; filename="{c["s"]["ref"]}-record.json"'})




@app.post("/s/{ref}/correct")
def do_correct(request: Request, ref: str, user: Person, field: Text, value: Text, note: Text = ""):
    actions.correct(user, ref, field, value, note)
    flash(request, "Corrected. The coded rules were run again.")
    return go(f"/s/{ref}#details")


@app.post("/s/{ref}/settle")
def do_settle(ref: str, user: Person, finding_id: Annotated[int, Form()], note: Text = ""):
    actions.settle(user, ref, finding_id, note)
    return go(f"/s/{ref}#findings")


@app.post("/s/{ref}/choose")
def do_choose(request: Request, ref: str, user: Person, other: Text, keep: Text = "", note: Text = ""):
    kept = actions.choose_broker(user, ref, other, keep, note)
    flash(request, f"{kept} goes on. {other if kept == ref else ref} is closed and stays on record.")
    return go(f"/s/{kept if user['role'] == 'assistant' else ref}")


@app.post("/s/{ref}/reopen")
def do_reopen(request: Request, ref: str, user: Person, note: Text = ""):
    actions.reopen(user, ref, note)
    flash(request, f"{ref} is open again.")
    return go(f"/s/{ref}")


@app.post("/s/{ref}/files")
def do_files(request: Request, ref: str, user: Person, note: Text = "", files: Annotated[list[UploadFile], File()] = []):
    actions.add_files(user, ref, [(f.filename or "file", f.file.read()) for f in files if f.filename], note)
    flash(request, "Added. The files are checked first, then the agents read the whole submission again.")
    return go(f"/s/{ref}")


@app.post("/s/{ref}/rerun")
def do_rerun(ref: str, user: Person):
    actions.rerun(user, ref)
    return go(f"/s/{ref}")


@app.post("/s/{ref}/ask")
def do_ask(request: Request, ref: str, user: Person, subject: Text, body: Text):
    d = actions.ask_broker(user, ref, subject, body)
    flash(request, d["note"])
    return go(f"/s/{ref}")


@app.post("/s/{ref}/hand-over")
def do_hand_over(request: Request, ref: str, user: Person, underwriter_id: Annotated[int, Form()], note: Text = ""):
    actions.hand_over(user, ref, underwriter_id, note)
    flash(request, f"{ref} is now with the underwriter.")
    return go("/work")


@app.post("/s/{ref}/decide")
def do_decide(request: Request, ref: str, user: Person, outcome: Text = "", reason: Text = ""):
    actions.decide(user, ref, outcome, reason)
    flash(request, f"{ref}: your decision is recorded.")
    return go(f"/s/{ref}")


@app.post("/s/{ref}/policy")
def do_policy(ref: str, user: Person):
    actions.resend_policy(user, ref)
    return go(f"/s/{ref}")


# --- one history per business ---------------------------------------------------------------------------

@app.get("/businesses")
def businesses(request: Request, user: Person, find: str = ""):
    return page(request, "businesses.html", user, rows=history.every(find), find=find, tax=history.show_tax)


@app.get("/business/{bid}")
def business(request: Request, bid: int, user: Person):
    return page(request, "business.html", user, **history.business(bid), tax=history.show_tax)


@app.post("/s/{ref}/business")
def do_business(request: Request, ref: str, user: Person, business_id: Annotated[int, Form()], note: Text = ""):
    actions.same_as_business(user, ref, business_id, note)
    flash(request, "Added to this business's history.")
    return go(f"/s/{ref}")


@app.get("/guide")
def guide_page(request: Request, user: Person, find: str = ""):
    return page(request, "guide.html", user, g=must("select * from guide_versions order by version desc limit 1"), find=find)


# --- documents ---------------------------------------------------------------------------------------------------------

def open_doc(doc_id: int) -> dict:
    d = must("select * from documents where id=%s", [doc_id])
    if d["submission_id"] is None:
        raise HTTPException(403, "Files from held email cannot be opened.")
    return d


@app.get("/doc/{doc_id}")
def view_doc(request: Request, doc_id: int, user: Person, page: int = 1, quote: str = ""):
    d = open_doc(doc_id)
    pages = q("select * from document_pages where document_id=%s order by page", [doc_id])
    p = next((x for x in pages if x["page"] == page), pages[0] if pages else None)
    boxes, cells, marks = [], set(), None
    if p and quote:
        if d["mime"] == docs.PDF and d["readable"] == "text":
            boxes = docs.highlight_boxes(bytes(d["content"]), p["page"], quote)
        elif p["cells"]:
            refs = set(re.findall(r"\b([A-Z]{1,2}\d+)=", quote))
            cells = refs or {c["ref"] for c in p["cells"] if docs.squash(c["value"]) in docs.squash(quote)}
        else:
            marks = _mark(p["text"], quote)
    grid = _grid(p["cells"]) if p and p["cells"] else None
    return templates.TemplateResponse(request, "doc.html", {"d": d, "pages": pages, "p": p, "boxes": boxes, "cells": cells, "grid": grid, "marks": marks, "quote": quote, "found": bool(boxes or cells or marks)})


def _grid(cells: list[dict]) -> dict:
    cols = max(c["col"] for c in cells)
    by = {(c["row"], c["col"]): c for c in cells}
    return {"cols": range(1, cols + 1), "rows": sorted({c["row"] for c in cells}), "at": by}


def _mark(text: str, quote: str) -> tuple[str, str, str] | None:
    m = re.search(r"\s+".join(map(re.escape, quote.split())), text, re.I) if quote.strip() else None
    return (text[:m.start()], m[0], text[m.end():]) if m else None


@app.get("/mail/{ref}")
def view_mail(request: Request, ref: str, user: Person, quote: str = ""):
    s = must("select id from submissions where ref=%s", [ref])
    mails = q("select * from emails where submission_id=%s order by id", [s["id"]])
    for m in mails:
        m["text"] = m["body"].strip() or phishing.html_to_text(m["html"])
        m["marks"] = _mark(m["text"], quote)
    return templates.TemplateResponse(request, "mail.html", {"mails": mails, "quote": quote, "found": any(m["marks"] for m in mails)})


@app.get("/page/{doc_id}/{n}")
def page_image(doc_id: int, n: int, user: Person):
    d = open_doc(doc_id)
    b = bytes(d["content"])
    if d["mime"] in ("image/png", "image/jpeg"):
        return Response(b, media_type=d["mime"], headers={"Cache-Control": "private, max-age=3600"})
    if d["mime"] != docs.PDF:
        raise HTTPException(404)
    return Response(docs.render_page(b, max(1, n)), media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


@app.get("/file/{doc_id}")
def file(doc_id: int, user: Person):
    d = open_doc(doc_id)
    safe = re.sub(r"[^\w.\- ]", "_", d["filename"])
    return Response(bytes(d["content"]), media_type="application/octet-stream", headers={"Content-Disposition": f'attachment; filename="{safe}"', "Content-Security-Policy": "sandbox"})


# --- held email and new submissions ------------------------------------------------------------------------------------

@app.get("/held")
def held(request: Request, user: Annotated[dict, role("assistant", "super")]):
    return page(request, "held.html", user, mails=q("select * from emails where verdict='held' order by id desc"), waiting=q("select id,from_name,from_addr,subject,received_at from emails where verdict='pending' order by id"),
                done=q("select e.*, u.name reviewer from emails e join users u on u.id=e.reviewed_by where verdict in ('released','rejected') order by reviewed_at desc limit 15"))


@app.get("/held/{email_id}")
def held_one(request: Request, email_id: int, user: Annotated[dict, role("assistant", "super")]):
    m = must("select e.*, u.name reviewer from emails e left join users u on u.id=e.reviewed_by where e.id=%s", [email_id])
    return page(request, "held_one.html", user, m=m, text=m["body"].strip() or phishing.html_to_text(m["html"]), links=phishing.links_in(m["body"], m["html"]), files=q("select filename,mime,size from documents where email_id=%s", [email_id]))


@app.post("/held/{email_id}")
def held_act(request: Request, email_id: int, user: Person, do: Text, reason: Text = ""):
    (actions.release if do == "release" else actions.reject)(user, email_id, reason)
    flash(request, "Released. The agents will read it next." if do == "release" else "Rejected. No agent will read it.")
    return go("/held")


@app.get("/new")
def new(request: Request, user: Annotated[dict, role("assistant")]):
    return page(request, "new.html", user)


@app.post("/new")
def new_post(request: Request, user: Annotated[dict, role("assistant")], broker_name: Text, broker_email: Text, subject: Text = "", note: Text = "", files: Annotated[list[UploadFile], File()] = []):
    got = [(f.filename or "file", f.file.read()) for f in files if f.filename]
    if not got:
        raise NotAllowed("Add at least one file.")
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", broker_email.strip()):
        raise NotAllowed("Enter the broker's email address.")
    inbox.store(provider_id=f"upload:{uuid4()}", source="upload", from_name=broker_name.strip(), from_addr=broker_email.strip(), subject=subject or "Added by hand", body=note, files=got, actor=user)
    flash(request, "Added. It is checked first, then the agents read it.")
    return go("/work")


# --- oversight ---------------------------------------------------------------------------------------------------------

@app.get("/insights")
def insights(request: Request, user: Annotated[dict, role("authority", "super")]):
    ds = q("""select d.*, u.name, s.ref, s.insured, r.outcome recommended from decisions d join users u on u.id=d.user_id join submissions s on s.id=d.submission_id
              left join recommendations r on r.id=d.recommendation_id order by d.id desc""")
    t = must("""select percentile_cont(0.5) within group (order by extract(epoch from prepared_at-created)) prep, percentile_cont(0.5) within group (order by extract(epoch from first_response_at-created)) resp, count(*) n
                from (select s.prepared_at, s.first_response_at, (select min(at) from audit_events a where a.submission_id=s.id) created from submissions s) x""")
    return page(request, "insights.html", user, ds=ds, judged=[d for d in ds if d["agreed"] is not None], t=t,
                mail=must("select count(*) n, count(*) filter (where verdict in ('held','released','rejected') and checked_at is not null) stopped, count(*) filter (where verdict='released') released from emails"),
                fixes=q("select v.field, count(*) n from extracted_values v where v.set_by is not null group by 1 order by 2 desc limit 8"),
                checks=q("select check_result, count(*) n from extracted_values where set_by is null group by 1 order by 2 desc"),
                runs=q("select agent, count(*) n, count(*) filter (where status='failed') failed, round(avg(extract(epoch from finished_at-started_at))) secs, sum(tokens_in) tin, sum(tokens_out) tout from agent_runs group by 1 order by min(id)"))


@app.get("/records")
def records(request: Request, user: Annotated[dict, role("authority", "super")], find: str = "", status: str = ""):
    where, params = ["true"], []
    if find:
        where.append("(s.insured ilike %s or s.ref ilike %s or s.broker_name ilike %s)")
        params += [f"%{find}%"] * 3
    if status in STATUS:
        where.append("s.status=%s")
        params.append(status)
    return page(request, "records.html", user, rows=queue(" and ".join(where), params, "s.id desc"), find=find, status=status, events=q("select a.*, s.ref from audit_events a left join submissions s on s.id=a.submission_id order by a.id desc limit 60"))


@app.get("/records.csv")
def records_csv(user: Annotated[dict, role("authority", "super")]):
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["reference", "insured", "decision", "decided by", "role", "limit then", "insured value then", "agents recommended", "agreed", "reason", "guide version", "time (UTC)"])
    for d in q("select d.*, u.name, s.ref, s.insured, r.outcome rec from decisions d join users u on u.id=d.user_id join submissions s on s.id=d.submission_id left join recommendations r on r.id=d.recommendation_id order by d.id"):
        row = [d["ref"], d["insured"], d["outcome"], d["name"], d["role"], d["limit_at_time"], d["tiv_at_time"], d["rec"], d["agreed"], d["reason"], d["guide_version"], d["created_at"].isoformat()]
        w.writerow(["'" + str(x) if str(x)[:1] in "=+-@" and str(x) else x for x in row])  # stop spreadsheets running text as formulas
    audit(user, "Decisions exported")
    return Response(out.getvalue(), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="decisions.csv"'})


@app.get("/admin")
def admin(request: Request, user: Annotated[dict, role("super")]):
    counts = {r["sample_key"]: r["n"] for r in q("select sample_key, count(*) n from emails where sample_key is not null group by 1")}
    return page(request, "admin.html", user, people=q("select * from users order by id"), LABELS=LABELS, classes=CLASSES, stance=stance, guides=q("select g.*, u.name by from guide_versions g left join users u on u.id=g.published_by order by version desc"),
                samples=inbox.samples(), counts=counts, address=inbox.address(), health=health(), brokers=q("select * from brokers order by name"))


@app.post("/admin/samples")
def admin_samples(request: Request, user: Annotated[dict, role("super")], keys: Annotated[list[str], Form()] = []):
    n = inbox.load_samples(keys, user)
    flash(request, f"{n} sample{'' if n == 1 else 's'} added to the inbox. The agents work through them one or two at a time." if n else "!Choose at least one sample.")
    return go("/admin")


@app.post("/admin/person")
def admin_person(request: Request, user: Annotated[dict, role("super")], id: Annotated[int, Form()], name: Text, title: Text, active: Text = "", limit: Text = "", password: Text = ""):
    actions.save_user(user, id, bool(active), limit, name, title, password)
    flash(request, "Saved.")
    return go("/admin#people")


@app.post("/admin/person/new")
def admin_new_person(request: Request, user: Annotated[dict, role("super")], name: Text, title: Text, email: Text, kind: Text, password: Text, limit: Text = ""):
    actions.add_user(user, name, title, email, kind, password, limit)
    flash(request, f"{name.strip()} can now sign in as {ROLE[kind].lower()}.")
    return go("/admin#people")


@app.post("/admin/guide")
async def admin_guide(request: Request, user: Annotated[dict, role("super")]):
    from starlette.concurrency import run_in_threadpool
    form = await request.form()
    v = await run_in_threadpool(actions.publish_guide, user, dict(form), str(form.get("note", "")))
    await run_in_threadpool(flash, request, f"Version {v} is published. New submissions use it. Earlier decisions keep the version they were made under.")
    return go("/admin#guide")


@app.post("/admin/broker")
def admin_broker(request: Request, user: Annotated[dict, role("super")], name: Text, domain: Text):
    domain = domain.strip().lower().lstrip("@")
    if not name.strip() or not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", domain) or domain in phishing.PERSONAL:
        raise NotAllowed("Enter a name and the broker's own domain. Personal mail services cannot be a known broker.")
    q("insert into brokers(name,domain) values (%s,%s) on conflict (domain) do update set name=excluded.name", [name.strip(), domain])
    audit(user, "Broker added", detail={"name": name, "domain": domain})
    return go("/admin#inbox")


@app.post("/admin/inbox")
def admin_inbox(request: Request, user: Annotated[dict, role("super")], address: Text = ""):
    address = address.strip()
    if address and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", address):
        raise NotAllowed("Enter a full email address.")
    set_setting("inbox_address", address)
    audit(user, "Inbox address changed", detail={"address": address})
    flash(request, "Saved.")
    return go("/admin#inbox")


@app.post("/admin/reset")
def admin_reset(request: Request, user: Annotated[dict, role("super")], sure: Text = ""):
    if sure.strip().lower() != "clear":
        raise NotAllowed('Type "clear" to confirm.')
    actions.reset_demo(user)
    flash(request, "Cleared. People, limits, brokers and guides were kept.")
    return go("/admin")


@app.get("/admin/quality")
def quality(request: Request, user: Annotated[dict, role("super", "authority")]):
    rows = []
    for x in inbox.samples():
        e = one("select * from emails where sample_key=%s order by id desc limit 1", [x["key"]])
        r: dict[str, Any] = {"x": x, "tests": [], "ref": None, "state": "Not loaded"}
        if e:
            want = x["expect"]
            if want.get("verdict") == "held":
                r["state"] = "Waiting" if e["verdict"] == "pending" else "Checked"
                if e["verdict"] != "pending":
                    r["tests"].append(("Held before any agent opened it", e["checked_at"] is not None and e["submission_id"] is None or e["verdict"] == "released", e["verdict"]))
            else:
                s = one("select * from submissions where email_id=%s", [e["id"]])
                r["state"] = "Held by mistake" if e["verdict"] == "held" else "Waiting" if not s or s["stage"] in pipeline.AGENT_STAGES else "Stopped early" if s["stage"] == "failed" else "Checked"
                if e["verdict"] == "held":
                    r["tests"].append(("Email let through", False, "held"))
                if s and r["state"] in ("Checked", "Stopped early"):
                    r["ref"] = s["ref"]
                    rec = one("select outcome from recommendations where submission_id=%s order by id desc limit 1", [s["id"]])
                    kinds = {f["kind"] for f in q("select kind from findings where submission_id=%s", [s["id"]])}
                    got = rec["outcome"] if rec else "none"
                    r["tests"].append((f"Recommends {' or '.join(OUTCOME[o].lower() for o in want['outcome'])}", got in want["outcome"], OUTCOME.get(got, got)))
                    for k in want["kinds"]:
                        r["tests"].append((f"Raises a finding about: {k}", k in kinds, "yes" if k in kinds else "no"))
                    r["tests"].append((f"Insured value is {money(want['tiv'])}", s["tiv"] == want["tiv"], money(s["tiv"])))
                    bad = must("select count(*) n from extracted_values where submission_id=%s and check_result='unverified'", [s["id"]])["n"]
                    r["tests"].append(("Every value has a matching source", bad == 0, f"{bad} unmatched"))
        rows.append(r)
    tests = [t for r in rows for t in r["tests"]]
    return page(request, "quality.html", user, rows=rows, passed=sum(bool(t[1]) for t in tests), total=len(tests))


@app.get("/policy-system")
def policy_page(request: Request, user: Person):
    return templates.TemplateResponse(request, "policy_system.html", {"policies": q("select * from policy_system_full.policies order by effective desc"), "rows": q("select * from policy_system_full.submissions order by updated_at desc limit 50"), "log": q("select * from policy_system_full.api_log order by id desc limit 25")})


# --- background work ---------------------------------------------------------------------------------------------------

@app.post("/api/tick")
def tick(user: Person):
    result = pipeline.tick()
    return {**result, "version": must("select coalesce(max(id),0) v from audit_events")["v"]}


@app.get("/api/version")
def version(user: Person):
    return {"version": must("select coalesce(max(id),0) v from audit_events")["v"]}


@app.post("/api/inbound")
async def inbound(request: Request):
    """Optional Resend webhook, so mail is read even when nobody has the site open."""
    from starlette.concurrency import run_in_threadpool
    secret, body = os.environ.get("RESEND_WEBHOOK_SECRET"), await request.body()
    if not secret:
        raise HTTPException(404)
    mid, ts, sigs = (request.headers.get(f"svix-{h}", "") for h in ("id", "timestamp", "signature"))
    want = b64encode(hmac.new(b64decode(secret.removeprefix("whsec_")), f"{mid}.{ts}.".encode() + body, hashlib.sha256).digest()).decode()
    fresh = ts.isdigit() and abs(time.time() - int(ts)) < 300
    if not fresh or not any(hmac.compare_digest(want, s.split(",", 1)[-1]) for s in sigs.split()):
        raise HTTPException(401, "Bad signature")
    event = json.loads(body)
    if event.get("type") == "email.received":
        await run_in_threadpool(inbox.fetch, event["data"]["email_id"])
        await run_in_threadpool(pipeline.tick)
    return {"ok": True}


@app.api_route("/full", methods=["GET", "POST"])
@app.api_route("/full/{path:path}", methods=["GET", "POST"])
def old_address(path: str = ""):
    """The site used to live at /full. Links from then still work."""
    return RedirectResponse("/" + path.lstrip("/"), 307)
