"""The extra coded checks of the full version. Pure functions, like rules.py, and covered by tests/test_full.py."""
import re
from datetime import date

from .guide import money
from .guide_full import STANCE, classify, stance
from .rules import NOT_QUOTE, OUTCOMES, incurred, loc_value, num, tax_key, to_date, total_value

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
