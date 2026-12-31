"""One history for each business, matched by federal tax ID. Used only by the full version."""
import re

from . import edition, policy
from .db import audit, must, one, q
from .rules import name_key, tax_key


def link(sid: int):
    """Called after the documents are read and after a person corrects a tax ID."""
    if not edition.full():
        return
    s = must("select id,insured,business_id,business_link from submissions where id=%s", [sid])
    row = one("select value from extracted_values where submission_id=%s and field='tax_id' and current order by id desc limit 1", [sid])
    tax = tax_key(row["value"]) if row else ""
    if not tax:
        if s["business_link"] == "tax_id":
            q("update submissions set business_id=null, business_link=null where id=%s", [sid])
        return
    q("insert into businesses(tax_id,name) values (%s,%s) on conflict (tax_id) do nothing", [tax, s["insured"]])
    b = must("select * from businesses where tax_id=%s", [tax])
    if s["business_id"] != b["id"] or s["business_link"] != "tax_id":
        q("update submissions set business_id=%s, business_link='tax_id' where id=%s", [b["id"], sid])
        audit("System", "Matched to a business by tax ID", submission=sid, detail={"business": b["name"]})


def for_rules(sid: int) -> dict | None:
    """What we already held, leaving this submission out."""
    s = must("select insured,business_id from submissions where id=%s", [sid])
    if not s["business_id"]:
        return None
    b = must("select * from businesses where id=%s", [s["business_id"]])
    others = q("select insured from submissions where business_id=%s and id<>%s", [b["id"], sid])
    names = {name_key(n): n for n in [b["name"], *(o["insured"] for o in others)] if name_key(n) != name_key(s["insured"])}
    claims = q("select loss_date,description,amount,source from past_claims where business_id=%s order by loss_date", [b["id"]])
    return {"name": b["name"], "names": list(names.values()), "claims": claims, "records": q("select * from past_records where business_id=%s order by on_date desc", [b["id"]])}


_TELLS = re.compile(r"\b(our (own |internal )?(records?|files|history)|previously (declined|submitted|insured with us)|(was|were|been) declined)\b", re.I)


def tells(sid: int, text: str) -> bool:
    """Would this message tell the broker something we know only from our own history? It may have come from another broker."""
    known = for_rules(sid) if edition.full() else None
    if not known:
        return False
    names = [*known["names"], *(r["broker"] for r in known["records"] if r["broker"])]
    written = name_key(" ".join(m["body"] for m in q("select body from emails where id=(select email_id from submissions where id=%s) or submission_id=%s", [sid, sid])))
    return bool(_TELLS.search(text)) or any(name_key(n) in name_key(text) and name_key(n) not in written for n in names)


def maybe(sid: int) -> list[dict]:
    """Businesses with the same name, when there is no tax ID to be sure. A person decides."""
    s = must("select insured,business_id from submissions where id=%s", [sid])
    if s["business_id"] or not name_key(s["insured"]):
        return []
    known = q("select b.id, b.name, b.tax_id from businesses b") + q("select b.id, s.insured as name, b.tax_id from submissions s join businesses b on b.id=s.business_id")
    return list({b["id"]: b for b in known if name_key(b["name"]) == name_key(s["insured"])}.values())


def confirm(user: dict, sid: int, business_id: int, note: str):
    b = must("select * from businesses where id=%s", [business_id])
    q("update submissions set business_id=%s, business_link='person' where id=%s", [b["id"], sid])
    audit(user, "Matched to a business by a person", submission=sid, detail={"business": b["name"], "reason": note})


def show_tax(t: str) -> str:
    return f"{t[:2]}-{t[2:]}"


def every(find: str = "") -> list[dict]:
    rows = q("""select b.*, count(s.id) n, max(s.received_at) last, count(distinct s.broker_email) brokers,
          (select count(*) from past_records p where p.business_id=b.id) past, (select coalesce(sum(amount),0) from past_claims c where c.business_id=b.id) past_cost,
          (select insured from submissions x where x.business_id=b.id order by id desc limit 1) latest_name
        from businesses b left join submissions s on s.business_id=b.id group by b.id order by max(s.received_at) desc nulls last, b.name""")
    f = find.strip().lower()
    digits = tax_key(f) or None
    names: dict[int, set[str]] = {}
    for x in q("select business_id, insured from submissions where business_id is not null"):
        names.setdefault(x["business_id"], set()).add(x["insured"].lower())
    return [r for r in rows if not f or f in r["name"].lower() or any(f in n for n in names.get(r["id"], ())) or digits == r["tax_id"]]


def business(bid: int) -> dict:
    """Everything about one business in one place, newest first."""
    b = must("select * from businesses where id=%s", [bid])
    subs = q("""select s.*, d.outcome decided, d.reason, d.created_at decided_at, u.name decided_by, r.outcome recommended from submissions s
        left join lateral (select * from decisions where submission_id=s.id order by id desc limit 1) d on true left join users u on u.id=d.user_id
        left join lateral (select outcome from recommendations where submission_id=s.id order by id desc limit 1) r on true where s.business_id=%s order by s.id desc""", [bid])
    past = q("select * from past_records where business_id=%s order by on_date desc", [bid])
    lines = [{"on": s["received_at"].date(), "s": s, "p": None} for s in subs] + [{"on": p["on_date"], "s": None, "p": p} for p in past]
    lines.sort(key=lambda x: x["on"], reverse=True)

    # A claim can be in our own records and on several loss runs. Show it once, with everywhere it was seen.
    claims: list[dict] = [{"on": c["loss_date"], "what": c["description"], "amount": c["amount"], "seen": [c["source"]]} for c in q("select * from past_claims where business_id=%s", [bid])]
    from .rules import to_date
    for c in q("select c.*, s.ref from claims c join submissions s on s.id=c.submission_id and s.round=c.round where s.business_id=%s order by c.id", [bid]):
        on = to_date(c["loss_date"])
        same = next((x for x in claims if on and x["on"] and abs((x["on"] - on).days) <= 7), None)
        if same:
            same["seen"].append(c["ref"])
        else:
            claims.append({"on": on, "what": c["description"] or c["line"] or "", "amount": (c["paid"] or 0) + (c["reserved"] or 0), "seen": [c["ref"]]})
    claims.sort(key=lambda x: str(x["on"]), reverse=True)

    facts = []
    for field, label in (("revenue", "Annual revenue"), ("employees", "Employees"), ("subcontracted_cost", "Subcontracted work"), ("operations", "What it does"), ("mailing_address", "Address"), ("current_carrier", "Insurer at the time")):
        seen = {x["submission_id"]: x["value"] for x in q("select submission_id,value from extracted_values v join submissions s on s.id=v.submission_id where s.business_id=%s and v.field=%s and v.current and v.value is not null", [bid, field])}
        if seen:
            facts.append({"field": field, "label": label, "by": seen, "changed": len({str(x).lower() for x in seen.values()}) > 1})
    names = list(dict.fromkeys([*(s["insured"] for s in subs), b["name"]]))
    found: dict[str, dict] = {}
    trouble = ""
    for n in names[:4]:
        got = policy.look_up(n)
        trouble = got.get("error", trouble)
        found.update({p["policy_no"]: p for p in got.get("policies", [])})
    return {"b": b, "names": names, "lines": lines, "claims": claims, "facts": facts, "subs": subs, "policies": list(found.values()), "trouble": trouble, "brokers": sorted({s["broker_name"] or s["broker_email"] for s in subs} | {p["broker"] for p in past if p["broker"]})}
