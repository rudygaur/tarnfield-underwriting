"""Checks that must never depend on a model. Pure functions, covered by tests/test_rules.py."""
import re
from datetime import date, datetime

from .guide import STANCE, classify, money, stance
from .phishing import same_sender

OUTCOMES = ["quote", "refer", "ask_broker", "decline"]
NOT_QUOTE = ["refer", "ask_broker", "decline"]


def num(s) -> float | None:
    if s is None:
        return None
    m = re.search(r"-?\d+(\.\d+)?", re.sub(r"[$,\s]", "", str(s)))
    if not m:
        return None
    mult = 1e6 if re.search(r"\d\s*(m|mm|million)\b", str(s), re.I) else 1e3 if re.search(r"\d\s*k\b", str(s), re.I) else 1
    return float(m[0]) * mult


def to_date(s) -> date | None:
    for f in ("%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(str(s).strip(), f).date()
        except ValueError:
            pass
    return None


def loc_value(l: dict) -> float:
    return sum(l.get(k) or 0 for k in ("building_value", "contents_value", "other_value"))


def schedule_total(locations: list[dict]) -> float | None:
    return sum(map(loc_value, locations)) if locations else None


def incurred(claims: list[dict]) -> float:
    return sum((c.get("paid") or 0) + (c.get("reserved") or 0) for c in claims)


def total_value(values: dict, locations: list[dict]) -> float | None:
    """The value used for authority: a person's correction first, then the schedule, then the application."""
    fixed = num(values.get("total_insured_value"))
    if fixed is not None:
        return fixed
    total = schedule_total(locations)
    return total if total is not None else num(values.get("application_tiv"))


def check_rules(values: dict, locations: list[dict], claims: list[dict], kinds: set[str], received: date, r: dict,
                top_limit: float | None, other_text: str = "", related: list[dict] | None = None, unread: list[str] | None = None, shared: list[str] | None = None) -> list[dict]:
    out: list[dict] = []

    def add(severity, kind, title, detail, clause=None, allows=NOT_QUOTE):
        out.append({"severity": severity, "kind": kind, "title": title, "detail": detail, "clause": clause, "allows": allows})

    v, total, applied = values, schedule_total(locations), num(values.get("application_tiv"))
    tiv = total_value(values, locations)

    missing = [n for k, n in (("application", "application form"), ("schedule", "schedule of locations and values"), ("loss_runs", "claims history (loss runs)")) if k not in kinds]
    if missing:
        add("stop", "missing", f"Missing: {', '.join(missing)}", "The submission cannot be decided without it. Ask the broker.", "G-5" if any("claims" in m for m in missing) else None)
    if unread:
        add("stop", "missing", f"Could not open: {', '.join(unread)}", "Ask the broker to send the file again as a PDF or Excel file.")
    if shared:
        add("stop" if missing else "check", "missing", "Files shared by link, not received yet", f"The email links to {', '.join(shared)}. Agents never open links. Ask the broker to attach the files, or open the link yourself if you trust it and add the files here.")
    if "application" in kinds:
        blanks = [n for k, n in (("insured_name", "name of the insured"), ("operations", "description of operations"), ("revenue", "annual revenue"), ("subcontracted_cost", "cost of subcontracted work"), ("signed_by", "signature")) if not v.get(k)]
        if blanks:
            add("check", "missing", f"Not found in the file: {', '.join(blanks)}", "Missing or unreadable. Check the original or ask the broker.")

    ex = r["excluded_states"]
    outside = [l for l in locations if (l.get("state") or "").upper() in ex]
    home = (v.get("state") or "").upper() in ex
    if home or (outside and sum(map(loc_value, outside)) > (total or 0) / 2):
        add("stop", "appetite", "Outside our territory", (f"Based in {v['state']}. " if home else "") + f"Excluded states: {', '.join(ex)}.", "G-1", ["decline"])
    elif outside:
        add("check", "appetite", "A location is in an excluded state", "; ".join(str(l["address"]) for l in outside), "G-1")

    ops = " ".join([v.get("operations") or "", v.get("class_code") or "", *(l.get("occupancy") or "" for l in locations)]).lower()
    hit = [x for x in r["excluded_operations"] if x.lower() in ops]
    if hit:
        add("stop", "appetite", "Excluded operations", f"The file describes: {', '.join(hit)}.", "G-2", ["decline"])

    rev = num(v.get("revenue"))
    if rev is not None and not r["min_revenue"] <= rev <= r["max_revenue"]:
        add("check", "appetite", "Outside our size range", f"Revenue is {money(rev)}. We write {money(r['min_revenue'])} to {money(r['max_revenue'])}.", "G-3")

    big = [l for l in locations if loc_value(l) > r["max_location_tiv"]]
    if big:
        add("check", "appetite", "One location is above our maximum", "; ".join(f"{l['address']}: {money(loc_value(l))}" for l in big), "G-4")
    if tiv is not None and tiv > r["max_total_tiv"]:
        add("check", "appetite", "Total insured value is above our maximum", f"{money(tiv)} against {money(r['max_total_tiv'])}.", "G-4")
    if tiv is None:
        add("check", "missing", "Total insured value is unknown", "Authority cannot be checked until this is filled in.")
    elif top_limit is not None and tiv > top_limit:
        add("check", "authority", "Needs higher authority", f"Total insured value is {money(tiv)}. The highest underwriter limit is {money(top_limit)}.")

    if "loss_runs" in kinds:
        valued = to_date(v.get("loss_run_valuation_date"))
        if valued is None:
            add("check", "missing", "Loss run date not found", f"Loss runs must be valued within {r['loss_run_max_age_days']} days.", "G-5")
        elif (received - valued).days > r["loss_run_max_age_days"]:
            add("stop", "missing", "Loss runs are out of date", f"Valued {(received - valued).days} days before the submission arrived. The limit is {r['loss_run_max_age_days']} days.", "G-5")
        years = re.search(r"(20\d\d)\D+(20\d\d)", v.get("loss_run_years") or "")
        if years and int(years[2]) - int(years[1]) + 1 < r["loss_run_years"]:
            add("stop", "missing", "Not enough years of claims history", f"Covers {years[1]} to {years[2]}. We need {r['loss_run_years']} years.", "G-5")

    cost = incurred(claims)
    if len(claims) > r["max_claims"] or cost > r["max_incurred"]:
        # One large loss may still be quoted under G-11. A pattern of many claims may not.
        allows = NOT_QUOTE if len(claims) > r["max_claims"] else OUTCOMES
        add("check", "claims", "Claims are above our limit", f"{len(claims)} claims, {money(cost)} incurred. The guide allows {r['max_claims']} claims and {money(r['max_incurred'])}.", "G-6", allows)

    frame = [l for l in locations if re.match(r"\s*(wood )?frame", l.get("construction") or "", re.I) and l.get("sprinklered") is False and loc_value(l) > r["frame_unsprinklered_max"]]
    if frame:
        add("check", "appetite", "Large frame building without sprinklers", "; ".join(f"{l['address']}: {money(loc_value(l))}" for l in frame), "G-7")
    old = [l for l in locations if l.get("year_built") and l["year_built"] < r["old_building_year"]]
    if old and not re.search(r"(roof|wiring|plumbing|heating)[^.]{0,80}(replaced|updated|renewed|upgraded)", other_text, re.I):
        add("check", "missing", "Older building: update dates needed", "; ".join(f"{l['address']}, built {l['year_built']}" for l in old), "G-8")

    if total is not None and applied is not None and abs(total - applied) / max(total, applied, 1) > r["schedule_tolerance_pct"] / 100:
        add("stop", "conflict", "Insured values disagree", f"The schedule adds up to {money(total)}. The application says {money(applied)}, a difference of {money(abs(total - applied))}.", "G-10")

    gl = num(v.get("gl_occurrence_limit"))
    if gl is not None and gl > r["max_gl_occurrence"]:
        add("check", "appetite", "Liability limit is above our maximum", f"{money(gl)} per occurrence requested. We offer up to {money(r['max_gl_occurrence'])}.", "G-12")

    for d in related or []:
        who, relation, start = d["broker_name"] or d["broker_email"], d.get("relation", "duplicate"), f" for cover from {d['effective']}" if d.get("effective") else ""
        if relation == "duplicate" and d.get("sure", True):
            add("stop", "duplicate", f"Same business as {d['ref']}", f"{d['insured']} also came in from {who}{start} ({d.get('why', 'same name')}). Both are paused: nobody can approve a quote on either until a person chooses which one to work with.")
        elif relation == "duplicate":
            add("check", "duplicate", f"Possibly the same business as {d['ref']}", f"{d['insured']}, from {who}{start} ({d['why']}). Check whether they are the same.")
        elif relation == "decided":
            add("stop", "duplicate", f"Already decided as {d['ref']}", f"{d['insured']} came in from {who}{start} and was {d['outcome']}. Check who represents them, and why this has come in again.")
        elif relation == "open_request":
            add("check", "history", f"Another open request: {d['ref']}", f"The same broker also asked{start}. Check that both are meant.", allows=OUTCOMES)
        elif relation == "returning":
            add("note", "history", f"Seen before as {d['ref']}", f"A new request, not a duplicate. The earlier one{start} from {who} was {d['outcome']}: {d['reason']}", allows=OUTCOMES)
    return out


SAME_REQUEST_DAYS = 90


def relate(me: dict, other: dict) -> str:
    """How another submission for the same business relates to this one. Each has status, effective and broker_email."""
    same_broker = same_sender(me["broker_email"], other["broker_email"])
    a, b = me["effective"], other["effective"]
    same_dates = not (a and b) or abs((a - b).days) <= SAME_REQUEST_DAYS  # an unknown date is treated as the same, so a person looks
    if other["status"] == "closed":
        return "closed"
    if other["status"] in ("quoted", "declined"):
        return "decided" if same_dates else "returning"
    return "open_request" if same_broker and not same_dates else "duplicate"


_TELLS = re.compile(r"\b(competing|duplicate|(another|other|different|second|multiple|several) (brokers?|submissions?|agenc(y|ies)))\b", re.I)


def tells_of_others(text: str, others: list[dict]) -> bool:
    """Would this message let one broker know that somebody else sent the same business?"""
    names = [x for o in others for x in (o["ref"], o["broker_name"], o["broker_email"].rsplit("@", 1)[-1]) if x]
    return bool(_TELLS.search(text)) or any(n.lower() in text.lower() for n in names)


def tax_key(s: str | None) -> str:
    digits = re.sub(r"\D", "", s or "")
    return digits if len(digits) == 9 else ""


def allowed_outcomes(findings: list[dict]) -> list[str]:
    """Outcomes that every rule finding still permits."""
    return [o for o in OUTCOMES if all(o in f["allows"] for f in findings)] or ["refer"]


def name_key(s: str) -> str:
    s = re.sub(r"\b(inc|llc|lp|llp|ltd|co|corp|company|corporation|incorporated)\b\.?", "", (s or "").lower().replace("&", "and"))
    return re.sub(r"[^a-z0-9]", "", s)


def address_key(s: str) -> str:
    s = (s or "").lower()
    for a, b in (("road", "rd"), ("street", "st"), ("avenue", "ave"), ("drive", "dr"), ("boulevard", "blvd")):
        s = re.sub(rf"\b{a}\b", b, s)
    return re.sub(r"[^a-z0-9]", "", s)[:24]


# --- the rest of the guide, and our own history -------------------------------------------------------------------------

CAUSES = {"fire": r"\bfires?\b|smoke", "water": r"\bwater|\bleak|burst|flood", "injury at the premises": r"\bslip|\btrip|\bfell\b|\bfall\b", "theft": r"\btheft|stolen|burglar"}


def more_rules(values: dict, locations: list[dict], claims: list[dict], received: date, r: dict) -> list[dict]:
    out: list[dict] = []

    def add(severity, kind, title, detail, clause, allows=NOT_QUOTE):
        out.append({"severity": severity, "kind": kind, "title": title, "detail": detail, "clause": clause, "allows": allows})

    v, tiv = values, total_value(values, locations)

    kinds = [c for c in classify(v, locations) if c["main"]]
    if kinds:
        first, view = kinds[0], stance(r, kinds[0]["id"])
        if view == "decline":
            add("stop", "appetite", f"We do not write this type of business: {first['name']}", first["note"], first["id"], ["decline"])
        elif view == "refer":
            add("check", "appetite", f"This type of business must be referred: {first['name']}", first["note"], first["id"])
        else:
            add("note", "appetite", f"Type of business: {first['name']} ({STANCE[view].lower()})", first["note"], first["id"], OUTCOMES)
        for c in kinds[1:]:
            if stance(r, c["id"]) in ("refer", "decline"):
                add("check", "appetite", f"The file also describes: {c['name']}", f"The guide says {STANCE[stance(r, c['id'])].lower()} for this. Check how much of the business it is. {c['note']}", c["id"], NOT_QUOTE if stance(r, c["id"]) == "decline" else OUTCOMES)
    elif v.get("operations") or v.get("class_code"):
        add("check", "appetite", "Type of business is not in the guide", "No clause matches what this business does. An underwriter has to judge it.", None)

    bare = [l for l in locations if l.get("sprinklered") is False and loc_value(l) > r["max_unsprinklered_value"]]
    if bare:
        add("check", "appetite", "Large building without sprinklers", "; ".join(f"{l['address']}: {money(loc_value(l))}" for l in bare), "P-4")
    for key, clause, title, text in (("wind_states", "P-11", "Windstorm area", "A separate wind deductible is needed. Check the distance to the coast."), ("quake_states", "P-12", "Earthquake area", "Earthquake is not included. Check the building's design.")):
        hit = [l for l in locations if (l.get("state") or "").upper() in r[key]]
        if hit:
            add("check", "appetite", title, f"{'; '.join(str(l['address']) for l in hit)}. {text}", clause, OUTCOMES)
    ded = num(v.get("property_deductible"))
    if ded is not None and tiv is not None and tiv > 5_000_000 and ded < r["min_property_deductible"]:
        add("check", "appetite", "Property deductible is too low", f"{money(ded)} requested. At least {money(r['min_property_deductible'])} is needed at this value.", "P-21", OUTCOMES)

    started = num(v.get("business_started"))
    if started and 1700 < started <= received.year and received.year - started < r["min_years_trading"]:
        add("check", "appetite", "New business", f"Trading since {started:.0f}. We refer anything under {r['min_years_trading']} years.", "L-1")
    sub, rev = num(v.get("subcontracted_cost")), num(v.get("revenue"))
    if sub and rev and sub / rev * 100 > r["max_subcontracted_pct"]:
        add("check", "appetite", "A lot of the work is subcontracted", f"{money(sub)} of {money(rev)}, or {sub / rev:.0%} of revenue. Our limit is {r['max_subcontracted_pct']}%.", "L-2")
    one_event, total = num(v.get("gl_occurrence_limit")), num(v.get("gl_aggregate_limit"))
    if one_event and total and not one_event <= total <= 3 * one_event:
        add("check", "conflict", "Liability limits do not fit together", f"{money(one_event)} for one event, {money(total)} in total.", "L-17", OUTCOMES)

    if not tax_key(v.get("tax_id")):
        add("note", "history", "No tax ID, so no history could be matched", "Ask for it with the next question to the broker. Until then this file stands alone.", "S-1", OUTCOMES)
    said = v.get("prior_cancellation") or ""
    if re.match(r"\s*yes\b", said, re.I):
        add("check", "history", "Cancelled or not renewed before", said[:300], "S-3")
    still_open = sum(c.get("reserved") or 0 for c in claims)
    if still_open > r["max_open_reserve"]:
        add("check", "claims", "Large open claims", f"{money(still_open)} is still reserved. Ask for the latest report.", "S-4")
    for cause, pattern in CAUSES.items():
        same = [c for c in claims if re.search(pattern, c.get("description") or "", re.I)]
        if len(same) > 1:
            add("check", "claims", f"Repeated claims from the same cause: {cause}", f"{len(same)} claims, {money(incurred(same))} incurred. Ask what was changed.", "S-5")
    start = to_date(v.get("effective_date"))
    if start and (start - received).days < r["min_days_to_start"]:
        add("check", "other", "Little time before cover starts", f"{max((start - received).days, 0)} days after the submission arrived.", "S-6", OUTCOMES)
    return out


def against_history(values: dict, claims: list[dict], history: dict | None, received: date) -> list[dict]:
    """Compares what the file says with what we already hold for the same tax ID.

    history: {name, names, records: [{on_date, kind, outcome, title, detail}], claims: [{loss_date, description, amount, source}]}
    """
    out: list[dict] = []
    if not history:
        return out

    def add(severity, title, detail, allows=NOT_QUOTE):
        out.append({"severity": severity, "kind": "history", "title": title, "detail": detail, "clause": "S-7", "allows": allows})

    if history["names"]:
        add("check", "This tax ID is on record under another name", f"We know it as {', '.join(history['names'])}. Ask why the name changed, and whether anything else did.", OUTCOMES)
    for x in history["records"]:
        if x["outcome"] == "declined":
            add("check", f"Declined before, on {x['on_date']}", x["detail"])
    ended = [x for x in history["records"] if x["outcome"] in ("cancelled", "not renewed") and (received - x["on_date"]).days <= 3 * 366]
    if ended and re.match(r"\s*no\b", values.get("prior_cancellation") or "", re.I):
        add("stop", "The form does not match our records", f"It says no policy was cancelled or refused in three years. Ours was {ended[0]['outcome']} on {ended[0]['on_date']}: {ended[0]['detail']}")
    years = re.search(r"(20\d\d)\D+(20\d\d)", values.get("loss_run_years") or "")
    if years:
        given = [to_date(c.get("loss_date")) for c in claims]
        lost = [c for c in history["claims"] if int(years[1]) <= c["loss_date"].year <= int(years[2])
                and not any(d and abs((d - c["loss_date"]).days) <= 7 for d in given)]
        if lost:
            add("stop", "A claim we know about is missing from the loss runs", "; ".join(f"{c['loss_date']}: {c['description']}, {money(c['amount'])}" for c in lost) + f". The loss runs say they cover {years[1]} to {years[2]}.")
    return out
