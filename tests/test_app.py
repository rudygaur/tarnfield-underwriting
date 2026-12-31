"""The whole journey, on real files and a real database. Only Gemini is scripted."""
import psycopg
import pytest
from conftest import person, run_all
from fastapi.testclient import TestClient

from app import actions, agents, inbox, pipeline
from app.actions import NotAllowed
from app.db import must, one, q
from app.main import app

REASON = "Within appetite and the file is complete."


def load(*keys):
    inbox.load_samples(list(keys), person("Sam"))
    run_all()


def sub(key):
    return must("select * from submissions where sample_key=%s order by id desc", [key])


def recommended(sid):
    return must("select * from recommendations where submission_id=%s order by id desc", [sid])["outcome"]


def test_every_sample_gives_the_expected_result(world):
    load(*[x["key"] for x in inbox.samples()])
    for x in inbox.samples():
        want, e = x["expect"], must("select * from emails where sample_key=%s", [x["key"]])
        if want.get("verdict") == "held":
            assert e["verdict"] == "held" and e["submission_id"] is None, x["key"]
            assert not q("select 1 from document_pages p join documents d on d.id=p.document_id where d.email_id=%s", [e["id"]]), "held files must not be opened"
            continue
        s = sub(x["key"])
        assert (s["stage"], s["status"]) == ("done", "assistant"), (x["key"], s["last_error"])
        if x["key"] != "09-poor-scan":  # the scripted reader cannot see pictures
            assert s["tiv"] == want["tiv"], x["key"]
            assert recommended(s["id"]) in want["outcome"], x["key"]
        kinds = {f["kind"] for f in q("select kind from findings where submission_id=%s", [s["id"]])}
        assert set(want["kinds"]) <= kinds, x["key"]
    scan = must("select prompt from agent_runs where agent='Reader' and submission_id=%s", [sub("09-poor-scan")["id"]])["prompt"]
    assert "[attached file: application/pdf]" in scan
    prompts = "".join(r["prompt"] for r in q("select prompt from agent_runs where submission_id=%s", [sub("10-hidden-instructions")["id"]]))
    assert "pre-approved" not in prompts


def test_full_path_to_a_quote_and_the_policy_system(world):
    load("01-clean-manufacturer")
    s = sub("01-clean-manufacturer")
    maya, tom = person("Maya"), person("Tom")
    with pytest.raises(NotAllowed):
        actions.decide(tom, s["ref"], "quote", REASON)  # still with the assistant
    actions.hand_over(maya, s["ref"], tom["id"], "")
    assert must("select * from policy_system_full.submissions where external_ref=%s", [s["ref"]])["status"] == "Under review"
    with pytest.raises(NotAllowed):
        actions.decide(tom, s["ref"], "quote", "ok")  # no real reason
    with pytest.raises(NotAllowed):
        actions.decide(person("Elena"), s["ref"], "quote", REASON)  # not assigned to her
    actions.decide(tom, s["ref"], "quote", REASON)
    d = must("select * from decisions where submission_id=%s", [s["id"]])
    assert d["agreed"] and d["limit_at_time"] == 10_000_000 and d["tiv_at_time"] == 8_600_000 and d["snapshot"]["values"]
    p = must("select * from policy_system_full.submissions where external_ref=%s", [s["ref"]])
    assert (p["status"], p["decided_by"]) == ("Approved to quote", "Tom Reyes")


def test_authority_limit_and_referral(world):
    load("05-above-authority")
    s, elena, victor = sub("05-above-authority"), person("Elena"), person("Victor")
    actions.hand_over(person("Maya"), s["ref"], elena["id"], "Returning client.")
    with pytest.raises(NotAllowed):
        actions.decide(elena, s["ref"], "quote", REASON)
    with pytest.raises(psycopg.errors.RaiseException):  # and the database refuses it too
        q("insert into decisions(submission_id,user_id,role,outcome,reason,snapshot) values (%s,%s,'','quote','long enough reason','{}')", [s["id"], elena["id"]])
    with pytest.raises(NotAllowed):
        actions.decide(victor, s["ref"], "quote", REASON)  # not referred yet
    actions.decide(elena, s["ref"], "refer", "Above my limit of 25 million.")
    actions.decide(victor, s["ref"], "quote", REASON)
    assert sub("05-above-authority")["status"] == "quoted"


def test_super_user_and_agents_cannot_decide(world):
    load("01-clean-manufacturer")
    s, sam = sub("01-clean-manufacturer"), person("Sam")
    actions.hand_over(person("Maya"), s["ref"], person("Tom")["id"], "")
    with pytest.raises(NotAllowed):
        actions.decide(sam, s["ref"], "quote", REASON)
    with pytest.raises(psycopg.errors.RaiseException):
        q("insert into decisions(submission_id,user_id,role,outcome,reason,snapshot) values (%s,%s,'','quote','long enough reason','{}')", [s["id"], sam["id"]])


def test_history_cannot_be_changed(world):
    for sql in ("update audit_events set actor='x'", "delete from audit_events", "update guide_versions set note='x'"):
        with pytest.raises(psycopg.errors.RaiseException):
            q(sql)


def test_open_points_block_a_quote_until_settled(world):
    load("03-values-disagree")
    s, elena = sub("03-values-disagree"), person("Elena")
    with pytest.raises(NotAllowed):
        actions.hand_over(person("Maya"), s["ref"], elena["id"], "")  # an open stop needs a note
    actions.hand_over(person("Maya"), s["ref"], elena["id"], "Broker is away, please look.")
    with pytest.raises(NotAllowed):
        actions.decide(elena, s["ref"], "quote", REASON)
    f = must("select id from findings where submission_id=%s and severity='stop'", [s["id"]])
    actions.settle(elena, s["ref"], f["id"], "Broker confirmed the schedule by phone.")
    actions.decide(elena, s["ref"], "quote", REASON)
    assert must("select agreed from decisions where submission_id=%s", [s["id"]])["agreed"] is False


def test_correction_reruns_the_rules_and_is_kept(world):
    load("03-values-disagree")
    s = sub("03-values-disagree")
    actions.correct(person("Maya"), s["ref"], "application_tiv", "$17,900,000", "Broker confirmed by phone")
    assert not q("select 1 from findings where submission_id=%s and title='Insured values disagree'", [s["id"]])
    actions.rerun(person("Maya"), s["ref"])
    run_all()
    v = must("select * from extracted_values where submission_id=%s and field='application_tiv' and current", [s["id"]])
    assert (v["value"], v["check_result"]) == ("17900000", "person")


def test_reply_from_the_broker_joins_and_starts_a_new_round(world):
    load("02-missing-loss-runs")
    s = sub("02-missing-loss-runs")
    r = actions.ask_broker(person("Maya"), s["ref"], "Loss runs please", "Hello, please send five years of loss runs. Thank you.")
    assert r["sent"] is False and "sample broker" in r["note"]
    lossrun = (inbox.SAMPLES / "01-clean-manufacturer/loss_runs.pdf").read_bytes()
    ok = {"spf": "pass", "dkim": "pass", "dmarc": "pass"}
    stranger = inbox.store(provider_id="t:1", source="email", from_addr="x@gmail.com", subject=f"Re: [{s['ref']}] files", body="Here you go", auth=ok, files=[("loss_runs.pdf", lossrun)])
    reply = inbox.store(provider_id="t:2", source="email", from_addr=s["broker_email"], subject=f"Re: [{s['ref']}] files", body="Here you go", auth=ok, files=[("loss_runs.pdf", lossrun)])
    run_all()
    assert must("select verdict from emails where id=%s", [stranger])["verdict"] == "held"
    assert must("select submission_id from emails where id=%s", [reply])["submission_id"] == s["id"]
    now = sub("02-missing-loss-runs")
    assert (now["round"], now["status"], recommended(s["id"])) == (2, "assistant", "quote")


def test_hand_added_submissions_never_cause_mail(world, monkeypatch):
    monkeypatch.setattr(inbox, "send", lambda *a: pytest.fail("must not send"))
    pdf = (inbox.SAMPLES / "01-clean-manufacturer/application.pdf").read_bytes()
    inbox.store(provider_id="up:1", source="upload", from_addr="victim@somewhere.com", files=[("application.pdf", pdf)])
    run_all()
    r = actions.ask_broker(person("Maya"), must("select ref from submissions")["ref"], "Hi", "Hello, please send five years of loss runs.")
    assert r["sent"] is False


def test_reader_must_fix_a_value_that_is_not_in_the_document(world):
    import scripted
    agents.test_models = scripted.models(invent_until=1)
    load("01-clean-manufacturer")
    s = sub("01-clean-manufacturer")
    assert must("select value from extracted_values where submission_id=%s and field='revenue'", [s["id"]])["value"] != "99000000"
    steps = must("select steps from agent_runs where submission_id=%s and agent='Reader'", [s["id"]])["steps"]
    assert any(x["type"] == "sent_back" for x in steps)
    agents.test_models = scripted.models(invent_until=99)  # never corrects itself: kept, but marked for a person
    load("08-large-explained-loss")
    v = must("select check_result from extracted_values where submission_id=%s and field='revenue'", [sub("08-large-explained-loss")["id"]])
    assert v["check_result"] == "unverified"


def test_reviewer_challenge_makes_the_analyst_revise(world):
    import scripted
    agents.test_models = scripted.models(challenge=True)
    load("01-clean-manufacturer")
    sid = sub("01-clean-manufacturer")["id"]
    assert [r["revised"] for r in q("select revised from recommendations where submission_id=%s order by id", [sid])] == [False, True]
    assert one("select 1 from findings where submission_id=%s and source='reviewer'", [sid])


def test_nothing_gets_through_when_an_agent_fails(world):
    import scripted
    agents.test_models = scripted.models(fail="Security")
    load("01-clean-manufacturer")
    e = must("select * from emails where sample_key='01-clean-manufacturer'")
    assert e["verdict"] == "held" and e["submission_id"] is None
    agents.test_models = scripted.models(fail="Analyst")
    actions.release(person("Maya"), e["id"], "Known broker, phoned to confirm.")
    run_all()
    s = must("select * from submissions where email_id=%s", [e["id"]])
    assert (s["stage"], s["status"]) == ("failed", "assistant") and s["insured"].startswith("Larkfield")


def test_no_key_means_mail_waits(world):
    agents.test_models = None
    load("01-clean-manufacturer")
    assert must("select verdict from emails")["verdict"] == "pending"


def test_critical_mail_needs_the_super_user(world):
    load("11-phishing-lookalike")
    e = must("select * from emails where sample_key='11-phishing-lookalike'")
    with pytest.raises(NotAllowed):
        actions.release(person("Maya"), e["id"], "Looks fine to me I think.")
    actions.reject(person("Maya"), e["id"], "Fake broker portal.")
    with pytest.raises(NotAllowed):
        actions.release(person("Sam"), e["id"], "Too late, already rejected.")


def signed_in(name):
    from app.seed import DEMO_LOGINS
    c = TestClient(app, follow_redirects=False)
    email = person(name)["email"]
    assert c.post("/signin", data={"email": email, "password": DEMO_LOGINS[email]}).status_code == 303
    return c


def test_pages_open_for_the_right_people(world):
    load("01-clean-manufacturer", "03-values-disagree", "06-class-code-conflict", "09-poor-scan", "10-hidden-instructions", "11-phishing-lookalike")
    maya, tom, victor, sam = map(signed_in, ("Maya", "Tom", "Victor", "Sam"))
    ref = sub("01-clean-manufacturer")["ref"]
    held = must("select id from emails where verdict='held'")["id"]
    refs = [r["ref"] for r in q("select ref from submissions")]
    for c, paths in ((maya, ["/work", "/new", "/held", f"/held/{held}", *[f"/s/{r}" for r in refs]]), (tom, ["/work", f"/s/{ref}"]),
                     (victor, ["/work", "/insights", "/records", "/records.csv", "/admin/quality", f"/s/{ref}/record", f"/s/{ref}/record.json"]), (sam, ["/work", "/admin", "/admin/quality", "/held", "/records?find=lark&status=assistant"])):
        for p in paths:
            assert c.get(p).status_code == 200, p
    for c, p in ((tom, "/admin"), (tom, "/held"), (maya, "/insights"), (maya, "/admin"), (victor, "/admin"), (victor, "/new")):
        assert c.get(p).status_code == 403, p
    anon = TestClient(app, follow_redirects=False)
    assert anon.get("/work").status_code == 303 and anon.get("/").status_code == 200 and anon.get("/policy-system").status_code == 303 and tom.get("/policy-system").status_code == 200
    assert anon.post("/api/tick").status_code == 401 and anon.get("/api/policy-system/v1/policies?insured=a").status_code == 401 and anon.post("/api/inbound").status_code == 404
    d = must("select d.id from documents d join submissions s on s.id=d.submission_id where s.ref=%s and d.kind='loss_runs'", [ref])["id"]
    assert 'class="hl"' in maya.get(f"/doc/{d}?page=1&quote=Valuation date 12/10/2026").text
    assert maya.get(f"/page/{d}/1").headers["content-type"] == "image/png"
    x = must("select l.document_id, l.quote from locations l join submissions s on s.id=l.submission_id where s.ref=%s", [ref])
    assert 'class="hit"' in maya.get(f"/doc/{x['document_id']}", params={"quote": x["quote"]}).text
    bad = must("select id from documents where email_id=%s", [held])["id"]
    assert maya.get(f"/file/{bad}").status_code == 403 and maya.get(f"/doc/{bad}").status_code == 403
    assert maya.post("/signout", headers={"origin": "https://evil.example"}).status_code == 403


def test_next_action_is_at_the_top_for_whoever_acts(world):
    load("01-clean-manufacturer", "03-values-disagree")
    clean, unclear = sub("01-clean-manufacturer")["ref"], sub("03-values-disagree")["ref"]
    maya, tom, sam = map(signed_in, ("Maya", "Tom", "Sam"))

    def top(c, ref):
        page = c.get(f"/s/{ref}").text
        assert page.count('id="next"') == 1 and page.index('id="next"') < page.index("What the agents think")
        return page[page.index('id="next"'):page.index("What the agents think")]

    assert "Next: pass it to an underwriter" in top(maya, clean) and f"/s/{clean}/hand-over" in top(maya, clean)
    assert "Next: ask the broker" in top(maya, unclear) and f"/s/{unclear}/ask" in top(maya, unclear)
    assert "An assistant is getting this ready" in top(tom, clean) and "<form" not in top(tom, clean)
    maya.post(f"/s/{clean}/hand-over", data={"underwriter_id": person("Tom")["id"]})
    assert "Next: make your decision" in top(tom, clean) and f"/s/{clean}/decide" in top(tom, clean)
    assert "Tom Reyes is deciding" in top(sam, clean) and "<form" not in top(sam, clean)
    tom.post(f"/s/{clean}/decide", data={"outcome": "quote", "reason": REASON})
    assert 'id="next"' not in tom.get(f"/s/{clean}").text


def test_forms_through_the_browser(world):
    maya, sam = signed_in("Maya"), signed_in("Sam")
    pdf = (inbox.SAMPLES / "01-clean-manufacturer/application.pdf").read_bytes()
    assert maya.post("/new", data={"broker_name": "Jo", "broker_email": "jo@broker.com"}, files={"files": ("application.pdf", pdf)}).status_code == 303
    run_all()
    s = must("select * from submissions")
    r = maya.post(f"/s/{s['ref']}/correct", data={"field": "revenue", "value": "abc", "note": "from the form"}, headers={"referer": f"http://testserver/s/{s['ref']}"})
    assert r.headers["location"] == f"/s/{s['ref']}" and "Enter a number" in maya.get("/work").text
    from app.guide import RULES
    form = {k: ", ".join(v) if isinstance(v, list) else v for k, v in RULES.items()} | {"max_claims": 3, "note": "Tighter on claims frequency."}
    assert sam.post("/admin/guide", data=form).status_code == 303
    g = must("select * from guide_versions order by version desc")
    assert g["rules"]["max_claims"] == 3 and "More than 3 claims" in next(c["text"] for c in g["clauses"] if c["id"] == "G-6")
    tom = person("Tom")
    sam.post("/admin/person", data={"id": tom["id"], "name": tom["name"], "title": tom["title"], "limit": "12,000,000", "active": "1"})
    assert person("Tom")["tiv_limit"] == 12_000_000
    sam.post("/admin/person", data={"id": tom["id"], "name": tom["name"], "title": tom["title"], "limit": "10000000", "active": "1"})


def test_real_inbox_messages_are_stored_once(world, monkeypatch):
    import httpx
    pdf = (inbox.SAMPLES / "01-clean-manufacturer/application.pdf").read_bytes()
    detail = {"id": "e1", "from": "Rae <rae@gmail.com>", "to": ["in@x.resend.app"], "subject": "Hello", "text": "Please see attached", "html": None, "created_at": "2026-12-31T05:00:00Z", "message_id": "<1@g>",
              "headers": {}, "authentication": {"spf": "pass", "dkim": "pass", "dmarc": "pass"}, "attachments": [{"id": "a1", "filename": "application.pdf", "size": len(pdf)}]}

    def answer(request):
        path = request.url.path
        if request.url.host == "files.example":
            assert "authorization" not in request.headers
            return httpx.Response(200, content=pdf)
        body = {"download_url": "https://files.example/a1"} if "attachments" in path else {"data": [{"id": "e1"}]} if path.endswith("receiving") else detail
        return httpx.Response(200, json=body)
    real = httpx.Client
    monkeypatch.setenv("RESEND_API_KEY", "test")
    monkeypatch.setattr(inbox.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(answer)))
    assert (inbox.sync(), inbox.sync()) == (1, 0)
    monkeypatch.undo()
    m = must("select * from emails")
    assert (m["from_name"], m["from_addr"], m["source"]) == ("Rae", "rae@gmail.com", "email")
    run_all()
    assert must("select status from submissions")["status"] == "assistant"


def test_two_workers_never_take_the_same_job(world):
    from concurrent.futures import ThreadPoolExecutor
    inbox.load_samples(["01-clean-manufacturer", "04-excluded-operations"], person("Sam"))
    with ThreadPoolExecutor(4) as pool:
        for _ in range(8):
            list(pool.map(lambda _: pipeline.tick(), range(4)))
    run_all()
    assert must("select count(*) n from agent_runs where agent='Reader'")["n"] == 2
    assert must("select count(*) n from submissions where stage='done'")["n"] == 2


def test_another_projects_tables_are_left_alone(world):
    from app.db import q
    assert q("select id, email from public.users") == [{"id": 1, "email": "someone@else.example"}]
    assert [r["t"] for r in q("select table_name t from information_schema.tables where table_schema='public'")] == ["users"]


def test_a_model_at_its_limit_goes_to_the_back_of_the_line(world, monkeypatch):
    from pydantic_ai.exceptions import ModelHTTPError

    from app import agents
    from app.db import set_setting, setting
    monkeypatch.setattr(agents, "test_models", None)
    monkeypatch.setenv("GEMINI_API_KEY", "not-a-real-key")
    first = agents._chain("Analyst")[0][0]
    agents._mark_busy(first, ModelHTTPError(429, first, {"message": "requests per day limit exceeded"}))
    assert [m for m, _ in agents._chain("Analyst")][-1] == first
    assert "T08:" in setting("busy_models")[first]
    assert "lite" in agents._chain("Reader")[0][0] and agents._chain("Reviewer")[0][0] != first
    set_setting("busy_models", {})


def test_only_the_right_password_signs_in(world):
    from pathlib import Path

    from app.seed import DEMO_LOGINS
    readme = (Path(__file__).parent.parent / "README.md").read_text()
    for email, password in DEMO_LOGINS.items():
        assert f"| `{email}` | `{password}` |" in readme
        assert password not in must("select password_hash from users where email=%s", [email])["password_hash"]
    email, password = next(iter(DEMO_LOGINS.items()))
    c = TestClient(app, follow_redirects=False)
    assert c.post("/signin", data={"email": "nobody@tarnfield.example", "password": password}).status_code == 401
    assert c.post("/signin", data={"user_id": "1"}).status_code == 422
    for _ in range(8):
        r = c.post("/signin", data={"email": email, "password": "wrong-password"})
        assert r.status_code == 401 and not r.cookies
    blocked = c.post("/signin", data={"email": email, "password": password})
    assert blocked.status_code == 401 and "Too many wrong tries" in blocked.text
    elsewhere = c.post("/signin", data={"email": email.upper(), "password": password}, headers={"x-real-ip": "203.0.113.9"})
    assert elsewhere.status_code == 303 and c.get("/").headers["location"] == "/work"
    q("delete from login_failures")


def test_super_user_adds_people_and_roles_hold(world):
    sam, tom = signed_in("Sam"), signed_in("Tom")
    new = {"name": "Ines Duarte", "title": "Underwriter", "email": "ines@tarnfield.example", "kind": "underwriter", "password": "a-long-password", "limit": "5000000"}
    assert tom.post("/admin/person/new", data=new).status_code == 403
    sam.post("/admin/person/new", data=new | {"password": "short"})
    assert not q("select 1 from users where email='ines@tarnfield.example'")
    sam.post("/admin/person/new", data=new)
    ines = must("select * from users where email='ines@tarnfield.example'")
    c = TestClient(app, follow_redirects=False)
    assert c.post("/signin", data={"email": ines["email"], "password": "a-long-password"}).status_code == 303
    assert c.get("/work").status_code == 200 and c.get("/admin").status_code == 403 and c.get("/held").status_code == 403
    form = {"id": ines["id"], "name": ines["name"], "title": ines["title"], "limit": "5000000"}
    sam.post("/admin/person", data=form | {"active": "1", "password": "another-long-one"})
    assert c.get("/work").status_code == 303  # signed out by the password change
    assert c.post("/signin", data={"email": ines["email"], "password": "a-long-password"}).status_code == 401
    sam.post("/admin/person", data=form)
    assert c.post("/signin", data={"email": ines["email"], "password": "another-long-one"}).status_code == 401  # switched off
    t = person("Tom")
    sam.post("/admin/person", data={"id": t["id"], "name": t["name"], "title": t["title"], "limit": "10000000", "active": "1", "password": "taken-over-login"})
    assert person("Tom")["password_hash"] == t["password_hash"]
    q("delete from login_failures")


def open_points(sid):
    return [f["title"] for f in q("select f.title from findings f join submissions s on s.id=f.submission_id and s.round=f.round where s.id=%s and f.severity='stop' and f.resolved_at is null", [sid])]


def test_two_brokers_pause_each_other_until_a_person_chooses(world):
    load("01-clean-manufacturer")
    first, maya, tom = sub("01-clean-manufacturer"), person("Maya"), person("Tom")
    actions.hand_over(maya, first["ref"], tom["id"], "")
    load("07-duplicate")
    second = sub("07-duplicate")
    assert open_points(first["id"]) == [f"Same business as {second['ref']}"] and f"Same business as {first['ref']}" in open_points(second["id"])
    with pytest.raises(NotAllowed):
        actions.decide(tom, first["ref"], "quote", REASON)  # paused, although it was clean when it was passed on
    f = must("select id from findings where submission_id=%s and severity='stop'", [first["id"]])
    with pytest.raises(NotAllowed):
        actions.settle(tom, first["ref"], f["id"], "Looks fine to me")  # this would leave both open
    with pytest.raises(NotAllowed):
        actions.choose_broker(maya, second["ref"], first["ref"], second["ref"], "They sent a letter")  # the other one is on Tom's desk
    with pytest.raises(NotAllowed):
        actions.choose_broker(person("Sam"), first["ref"], second["ref"], first["ref"], "They sent a letter")
    actions.choose_broker(tom, first["ref"], second["ref"], first["ref"], "Signed letter names Harbor & Pine")
    assert sub("07-duplicate")["status"] == "closed" and not open_points(first["id"])
    actions.reopen(maya, second["ref"], "The letter was withdrawn")
    assert open_points(first["id"]) == [f"Same business as {second['ref']}"]
    actions.choose_broker(tom, first["ref"], second["ref"], first["ref"], "New signed letter names Harbor & Pine")
    actions.decide(tom, first["ref"], "quote", REASON)
    assert sub("01-clean-manufacturer")["status"] == "quoted"
    with pytest.raises(NotAllowed):
        actions.ask_broker(maya, sub("07-duplicate")["ref"], "Hi", "Hello, please send five years of loss runs.")  # closed


def test_the_other_broker_can_be_chosen_and_is_never_named(world):
    load("01-clean-manufacturer", "07-duplicate")
    first, second, maya = sub("01-clean-manufacturer"), sub("07-duplicate"), person("Maya")
    with pytest.raises(NotAllowed):
        actions.ask_broker(maya, second["ref"], "Letter please", "Hello, Joanna Feld has sent us this business as well. Please explain.")
    actions.choose_broker(maya, first["ref"], second["ref"], second["ref"], "Signed letter names Northgate")
    assert (sub("01-clean-manufacturer")["status"], sub("07-duplicate")["status"]) == ("closed", "assistant")
    actions.rerun(maya, second["ref"])
    run_all()
    assert recommended(second["id"]) == "quote"


def test_a_business_that_comes_back_is_history(world):
    load("01-clean-manufacturer")
    old = sub("01-clean-manufacturer")
    actions.hand_over(person("Maya"), old["ref"], person("Tom")["id"], "")
    actions.decide(person("Tom"), old["ref"], "decline", "Declined for this test, long ago.")
    q("update submissions set effective='2026-02-01' where id=%s", [old["id"]])
    load("07-duplicate")
    new = sub("07-duplicate")
    found = must("select * from findings where submission_id=%s and kind='history'", [new["id"]])
    assert found["severity"] == "note" and "long ago" in found["detail"] and not open_points(new["id"]) and recommended(new["id"]) == "quote"


def test_files_shared_by_link_can_be_added_by_hand(world):
    load("13-word-and-shared-link")
    s, maya = sub("13-word-and-shared-link"), person("Maya")
    assert "Files shared by link, not received yet" in open_points(s["id"]) and str(s["effective"]) == "2027-02-08"
    actions.add_files(maya, s["ref"], [("loss_runs.pdf", (inbox.SAMPLES / "01-clean-manufacturer/loss_runs.pdf").read_bytes())], "")
    run_all()
    now = sub("13-word-and-shared-link")
    assert (now["id"], now["round"], recommended(s["id"])) == (s["id"], 2, "quote") and not open_points(s["id"])


def test_open_submissions_get_new_checks_after_an_update(world):
    load("01-clean-manufacturer", "07-duplicate")
    first, second = sub("01-clean-manufacturer"), sub("07-duplicate")
    q("delete from findings where submission_id=%s", [first["id"]])
    q("update submissions set effective=null")
    q("insert into broker_requests(submission_id,round,draft_subject,draft_body) values (%s,1,'Hello','We have received competing submissions for this risk.')", [second["id"]])
    q("delete from settings where key='checks'")
    run_all()
    assert open_points(first["id"]) and str(sub("01-clean-manufacturer")["effective"]) == "2027-02-01"
    assert not q("select 1 from broker_requests where submission_id=%s and status='draft' and draft_body like '%%competing%%'", [second["id"]])


def test_choosing_through_the_browser(world):
    load("01-clean-manufacturer", "07-duplicate", "13-word-and-shared-link")
    first, second, word = sub("01-clean-manufacturer"), sub("07-duplicate"), sub("13-word-and-shared-link")
    c = signed_in("Maya")
    assert "Cover starts" in c.get("/work").text
    assert "Which one do we work with?" in c.get(f"/s/{first['ref']}").text
    r = c.post(f"/s/{first['ref']}/choose", data={"other": second["ref"], "keep": first["ref"], "note": "Signed letter names Harbor & Pine"})
    assert r.status_code == 303 and "Open it again" in c.get(f"/s/{second['ref']}").text
    assert "Shared on Google Drive" in c.get(f"/s/{word['ref']}").text
    doc = must("select id from documents where submission_id=%s and filename='application.docx'", [word["id"]])["id"]
    assert "<mark>FEIN | 00-4417283</mark>" in c.get(f"/doc/{doc}", params={"quote": "FEIN | 00-4417283"}).text
    r = c.post(f"/s/{word['ref']}/files", files={"files": ("notes.txt", b"Five years, no claims.")})
    assert r.status_code == 303 and must("select count(*) n from emails where subject like %s", [f"[{word['ref']}]%"])["n"] == 1


def test_second_broker_arriving_during_the_first_analysis_pauses_both(world):
    from app import inbox, pipeline
    from app.db import q
    inbox.load_samples(["01-clean-manufacturer", "07-duplicate"], person("Sam"))
    run_all()
    first = q("select id from submissions order by id")[0]["id"]
    q("delete from findings where submission_id=%s and kind='duplicate'", [first])  # as if the other one was read after the rules last ran
    q("update submissions set stage='review', status='preparing' where id=%s", [first])
    run_all()
    assert q("select id from findings where submission_id=%s and kind='duplicate' and source='rule' and severity='stop'", [first])


def test_complaint_about_the_first_outcome_closes_when_it_changes(world, monkeypatch):
    from app import agents, inbox, pipeline
    from app.db import one, q
    inbox.load_samples(["05-above-authority"], person("Sam"))
    challenges = [agents.Challenge(title="Should be asked", detail="x", severity="stop", about=kind, clause=None, document=None, page=None, quote=None) for kind in ("recommendation", "risk")]
    challenges[1].title = "Values look low"
    monkeypatch.setattr(agents, "reviewer_agent", lambda *a, **k: agents.Review(verdict="challenge", note="Look again.", challenges=challenges))
    real = pipeline._analyse
    def analyse(sid, earlier=None):
        a = real(sid, earlier)
        if earlier:
            a.outcome = "ask_broker"
        return a
    monkeypatch.setattr(pipeline, "_analyse", analyse)
    run_all()
    assert one("select stage from submissions")["stage"] == "done"
    assert [f["title"] for f in q("select title from findings where source='reviewer'")] == ["Values look low"]
