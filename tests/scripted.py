"""Scripted stand-ins for Gemini, used only by the tests. They read the sample layout with simple patterns, so the whole
pipeline can be tested for free and gives the same answer every time. The real app never imports this file."""
import json
import re

from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel

LABELS = {"Named insured": "insured_name", "Mailing address": "mailing_address", "Business started": "business_started", "FEIN": "tax_id", "Description of operations": "operations", "General liability class code": "class_code",
          "Annual revenue": "revenue", "Annual payroll": "payroll", "Employees": "employees", "Subcontracted cost": "subcontracted_cost", "Lines requested": "lines_requested", "Total insured value": "application_tiv",
          "General liability limit, each occurrence": "gl_occurrence_limit", "General liability aggregate": "gl_aggregate_limit", "Property deductible": "property_deductible", "Proposed effective date": "effective_date",
          "Current carrier": "current_carrier", "Signed by": "signed_by"}
MONEY = {"revenue", "payroll", "employees", "subcontracted_cost", "application_tiv", "gl_occurrence_limit", "gl_aggregate_limit", "property_deductible"}


def text_of(messages) -> str:
    c = messages[0].parts[-1].content
    return c if isinstance(c, str) else "\n".join(x for x in c if isinstance(x, str))


def split_docs(text: str) -> list[tuple[int, str, str]]:
    return [(int(n), name, body) for n, name, body in re.findall(r'<document number="(\d+)" name="([^"]*)">\n(.*?)\n</document>', text, re.S)]


def iso(s: str) -> str:
    m = re.fullmatch(r"(\d\d)/(\d\d)/(\d{4})", s.strip())
    return f"{m[3]}-{m[1]}-{m[2]}" if m else s


def read(text: str, invent: bool = False) -> dict:
    from app.agents import FIELDS
    out: dict = {"documents": [], "values": [], "not_found": [], "locations": [], "claims": []}
    for n, name, body in split_docs(text):
        if n == 0:
            continue
        kind = "application" if "application" in name else "schedule" if "schedule" in name else "loss_runs" if "loss" in name else "other"
        out["documents"].append({"document": n, "kind": kind})
        def add(field, value, quote):
            out["values"].append({"field": field, "value": value, "document": n, "page": 1, "quote": quote})
        if kind == "application":
            for line in body.splitlines():
                for label, field in LABELS.items():
                    if line.startswith((label + " ", label + " | ")):
                        v = line[len(label):].strip(" |")
                        add(field, re.sub(r"[$,]", "", v) if field in MONEY else iso(v), line)
                        if field == "mailing_address" and (m := re.search(r"\b([A-Z]{2}) \d{5}", v)):
                            add("state", m[1], line)
        if kind == "schedule":
            for line in body.splitlines():
                c = dict(re.findall(r"([A-Z])\d+=([^|]*?)(?: \||$)", line))
                if c.get("A", "").isdigit() and "B" in c:
                    out["locations"].append({"document": n, "page": 1, "quote": line, "address": c.get("B"), "state": c.get("C"), "construction": c.get("D"), "year_built": int(c["E"]), "occupancy": c.get("F"),
                                             "sprinklered": c.get("G") == "Yes", "building_value": float(c.get("H", 0)), "contents_value": float(c.get("I", 0)), "other_value": float(c.get("J", 0))})
        if kind == "loss_runs":
            if m := re.search(r"Policy years covered (\d{4}) to (\d{4})", body):
                add("loss_run_years", f"{m[1]}-{m[2]}", m[0])
            if m := re.search(r"Valuation date (\S+)", body):
                add("loss_run_valuation_date", iso(m[1]), m[0])
            for m in re.finditer(r"^(\d\d/\d\d/\d{4}) (General liability|Property) (.*?)\$([\d,]+) \$([\d,]+) (Open|Closed)", body, re.S | re.M):
                out["claims"].append({"document": n, "page": 1, "quote": m[0], "loss_date": iso(m[1]), "line": m[2], "description": " ".join(m[3].split()), "paid": float(m[4].replace(",", "")), "reserved": float(m[5].replace(",", "")), "status": m[6]})
    if invent:
        next(v for v in out["values"] if v["field"] == "revenue")["value"] = "99000000"
    have = {v["field"] for v in out["values"]}
    out["not_found"] = [{"field": f, "why": "Not in the file"} for f in FIELDS if f not in have]
    return out


def models(invent_until: int = 0, challenge: bool = False, fail: str = ""):
    calls = {"Reader": 0}

    def model(agent: str):
        def reply(messages, info):
            if agent == fail:
                raise RuntimeError("scripted failure")
            text = text_of(messages)
            if agent == "Security":
                bad = re.search(r"password|bank|secure portal", text.split("<untrusted_email>")[-1], re.I)
                return ModelResponse(parts=[ToolCallPart("submit_verdict", {"verdict": "phishing" if bad else "legitimate", "why": "Scripted answer.", "warning_signs": []})])
            if agent == "Reader":
                calls["Reader"] += 1
                return ModelResponse(parts=[ToolCallPart("save_details", read(text, invent=calls["Reader"] <= invent_until))])
            if agent == "Reviewer":
                ch = [{"title": "Scripted challenge", "detail": "Look again.", "severity": "check", "clause": None, "document": None, "page": None, "quote": None}] if challenge else []
                return ModelResponse(parts=[ToolCallPart("submit_review", {"verdict": "challenge" if challenge else "agree", "note": "Checked values and claims against the documents.", "challenges": ch})])
            answers = {p.tool_name: p.content for m in messages for p in m.parts if p.part_kind == "tool-return"}
            if "check_rules" not in answers:
                record = json.loads(text.split("\n", 1)[1].split("\n\n<document", 1)[0])
                return ModelResponse(parts=[ToolCallPart("check_rules", {}), ToolCallPart("look_up_policies", {"business_name": record["values"].get("insured_name", {}).get("value") or "unknown"}), ToolCallPart("find_similar_submissions", {})])
            rules = answers["check_rules"]
            allowed, kinds = rules["allowed"], {f["kind"] for f in rules["findings"]}
            outcome = "quote" if "quote" in allowed and "claims" not in kinds else "decline" if allowed == ["decline"] else "ask_broker" if kinds & {"missing", "conflict"} else "refer"
            findings = []
            roofing = re.search(r"[^\n.]*roofing[^\n.]*", text)
            if roofing:
                findings.append({"severity": "stop", "kind": "conflict", "title": "Class code does not match the work", "text": "The covering note mentions roofing. The application does not.", "clause": "G-9", "document": 0, "page": 1, "quote": roofing[0].strip()})
                outcome = "ask_broker"
            app = next((d for d in split_docs(text) if "application" in d[1]), None)
            line = next((x for x in app[2].splitlines() if x.startswith("Annual revenue")), None) if app else None
            point = {"text": "Revenue is within our range.", "clause": "G-3", "document": app[0], "page": 1, "quote": line} if app and line else {"text": "The coded rules were checked.", "clause": None, "document": None, "page": None, "quote": None}
            return ModelResponse(parts=[ToolCallPart("submit_analysis", {
                "outcome": outcome, "summary": "Scripted summary for tests.", "reasons_for": [point],
                "reasons_against": [{"text": f["title"], "clause": f["clause"], "document": None, "page": None, "quote": None} for f in rules["findings"]], "findings": findings,
                "judged_clauses": [{"clause": "G-9", "result": "not_met" if roofing else "met", "why": "Scripted."}, {"clause": "G-11", "result": "not_relevant", "why": "Scripted."}],
                "broker_request": {"subject": "More information needed", "body": "Hello, please send the items listed below. Thank you. Submissions team, Tarnfield Commercial Insurance"} if outcome == "ask_broker" else None})])
        return FunctionModel(reply)
    return model
