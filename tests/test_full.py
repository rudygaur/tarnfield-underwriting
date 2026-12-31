"""The full version at /full: one history per business, the fuller guide, and nothing leaking into the first version."""
from datetime import date

import pytest
from conftest import run_all

from app import edition, guide_full, rules_full
from app.guide import RULES
from app.guide_full import RULES_FULL, classify, clauses_full, relevant

DAY = date(2026, 12, 31)
FILE = {"class_code": "12361 Building material dealers", "operations": "Wholesale of tile. No installation work.", "tax_id": "00-1112223", "revenue": "20000000", "subcontracted_cost": "0", "effective_date": "2027-02-01",
        "gl_occurrence_limit": "1000000", "gl_aggregate_limit": "2000000", "business_started": "1994", "property_deductible": "25000", "prior_cancellation": "No", "loss_run_years": "2022-2026"}
PLACE = {"address": "1 Main St", "state": "OH", "sprinklered": True, "building_value": 4e6, "contents_value": 2e6, "other_value": 0, "occupancy": "Warehouse and offices"}


def titles(found):
    return [f["title"] for f in found]


def check(values=None, locations=None, claims=(), rules=None):
    return rules_full.more_rules({**FILE, **(values or {})}, locations or [PLACE], list(claims), DAY, rules or RULES_FULL)


def test_guide_is_complete_and_has_no_repeats():
    clauses = clauses_full(RULES_FULL)
    ids = [c["id"] for c in clauses]
    assert len(ids) == len(set(ids)) and len(ids) > 130
    assert not [c for c in clauses if "{" in c["text"]]
    assert {c["id"].split("-")[0] for c in clauses} == set(guide_full.SECTIONS)
    assert all(RULES_FULL[k] == v for k, v in RULES.items())


def test_clean_file_raises_only_a_note():
    assert [(f["severity"], f["clause"]) for f in check()] == [("note", "C-26")]


@pytest.mark.parametrize("ops,code,first", [
    ("Machining of metal goods and pipe fittings", "56915 Metal goods", "C-1"), ("Interior carpentry and office fit-outs. No roofing.", "91341 Carpentry, interior", "C-53"),
    ("Makes kitchen cabinets", "59782 Furniture manufacturing, wood", "C-12"), ("Three taverns", "16916 Taverns with sale of alcoholic beverages", "C-39"), ("Refrigerated warehouse", "Cold storage", "C-30")])
def test_type_of_business(ops, code, first):
    found = classify({"operations": ops, "class_code": code}, [])
    assert found[0]["id"] == first and "C-59" not in [c["id"] for c in found]


@pytest.mark.parametrize("change,clause", [
    ({"business_started": "2025"}, "L-1"), ({"subcontracted_cost": "6000000"}, "L-2"), ({"gl_aggregate_limit": "5000000"}, "L-17"), ({"tax_id": None}, "S-1"),
    ({"prior_cancellation": "Yes, non-renewed in 2025"}, "S-3"), ({"effective_date": "2027-01-04"}, "S-6"), ({"property_deductible": "5000"}, "P-21")])
def test_numbers_in_the_guide(change, clause):
    assert clause in [f["clause"] for f in check(change)]


def test_places_and_claims():
    assert "P-12" in [f["clause"] for f in check(locations=[{**PLACE, "state": "CA"}])]
    assert "P-4" in [f["clause"] for f in check(locations=[{**PLACE, "sprinklered": False, "building_value": 11e6}])]
    fires = [{"description": "Fire in dryer", "paid": 10, "reserved": 0}, {"description": "Kitchen fire", "paid": 5, "reserved": 120_000}]
    assert {"S-4", "S-5"} <= {f["clause"] for f in check(claims=fires)}


def test_super_user_can_change_a_stance():
    found = check(rules={**RULES_FULL, "classes": {"C-26": "decline"}})
    assert found[0]["severity"] == "stop" and found[0]["allows"] == ["decline"]


def test_agents_get_only_matching_types_of_business():
    given = relevant(clauses_full(RULES_FULL), classify(FILE, [PLACE]))
    kinds = [c["id"] for c in given if c["id"].startswith("C-")]
    assert "C-26" in kinds and len(kinds) <= 3 and len(given) > 60


def test_history_rules():
    old = {"name": "Old Name LLC", "names": ["Old Name LLC"], "claims": [{"loss_date": date(2024, 3, 5), "description": "Fire", "amount": 88_500, "source": "x"}],
           "records": [{"on_date": date(2025, 2, 1), "kind": "policy", "outcome": "cancelled", "title": "", "detail": "Unpaid premium."}]}
    found = rules_full.against_history(FILE, [], old, DAY)
    assert [f["severity"] for f in found] == ["check", "stop", "stop"]
    same = [{"loss_date": "2024-03-06", "paid": 1, "reserved": 0}]
    assert "A claim we know about is missing from the loss runs" not in titles(rules_full.against_history(FILE, same, old, DAY))
    assert rules_full.against_history(FILE, [], None, DAY) == []


@pytest.fixture
def full(world):
    from app import actions
    from app.db import one, q
    with edition.use("full"):
        actions.reset_demo(one("select * from users where role='super'"))
        q("delete from emails")
        yield


def load(*keys):
    from app import inbox
    inbox.load_samples(list(keys), "System")
    run_all()


def case(key):
    from app.db import must
    return must("select * from submissions where sample_key=%s", [key])


def test_new_name_same_tax_id(full):
    from app import history
    from app.db import q
    load("14-history-by-tax-id", "15-fuller-guide")
    s = case("14-history-by-tax-id")
    assert s["ref"].startswith("TCF-") and s["business_link"] == "tax_id"
    found = {f["title"]: f for f in q("select * from findings where submission_id=%s", [s["id"]])}
    assert found["A claim we know about is missing from the loss runs"]["severity"] == "stop"
    assert "This tax ID is on record under another name" in found and "Declined before, on 2024-11-18" in found
    page = history.business(s["business_id"])
    assert page["names"] == ["Brightwater Millwork Inc", "Brightwater Cabinets LLC"] and len(page["lines"]) == 3
    assert [len(c["seen"]) for c in page["claims"]] == [1, 2]  # the 2023 fire was seen twice and is shown once
    tavern = case("15-fuller-guide")
    assert "C-39" in [f["clause"] for f in q("select clause from findings where submission_id=%s", [tavern["id"]])]


def test_a_broker_never_learns_what_only_our_history_shows(full):
    from app import actions, history
    from app.db import q
    load("14-history-by-tax-id")
    s = case("14-history-by-tax-id")
    for text in ("Was the business called Brightwater Cabinets before?", "Our records show a fire in 2024.", "It was declined in 2024.", "Did Sable Creek Agency place it?"):
        assert history.tells(s["id"], text), text
        with pytest.raises(actions.NotAllowed):
            actions.ask_broker(q("select * from users where role='assistant'")[0], s["ref"], "Question", text + " Please let us know.")
    assert not history.tells(s["id"], "Please list every name Brightwater Millwork Inc has used under this tax ID, and send loss runs from every insurer.")


def test_versions_do_not_share_anything(full):
    from app import inbox
    from app.db import must
    load("13-word-and-shared-link")
    assert case("13-word-and-shared-link")["business_id"]
    with edition.use("core"):
        assert must("select count(*) n from submissions")["n"] == 0
        assert not [c for c in must("select clauses from guide_versions order by version desc limit 1")["clauses"] if c["id"].startswith("C-")]
        assert len(inbox.samples()) == 13
        assert must("select count(*) n from policy_system.submissions")["n"] == 0
    assert len(inbox.samples()) == 15


def test_a_person_links_a_file_without_a_tax_id(full):
    from app import actions, history
    from app.db import q
    load("13-word-and-shared-link", "02-missing-loss-runs")
    s = case("02-missing-loss-runs")
    known = case("13-word-and-shared-link")["business_id"]
    assert not s["business_id"] and history.maybe(s["id"]) == []
    q("update submissions set insured='Marlowe Tile Supply, Inc.' where id=%s", [s["id"]])
    assert [b["id"] for b in history.maybe(s["id"])] == [known]
    actions.same_as_business(q("select * from users where role='assistant'")[0], s["ref"], known, "Confirmed by phone with the broker")
    assert case("02-missing-loss-runs")["business_link"] == "person"
    actions.correct(q("select * from users where role='assistant'")[0], s["ref"], "tax_id", "00-5529041", "On the signed form")
    assert case("02-missing-loss-runs")["business_id"] != known


def test_pages_and_sign_in_across_versions(full):
    from fastapi.testclient import TestClient

    from app.db import must, q
    from app.main import _new_session, app, cookie
    load("14-history-by-tax-id")
    with edition.use("core"):
        name, token = cookie(), _new_session(must("select * from users where role='super'"))
    c = TestClient(app)
    c.cookies.set(name, token)
    r = c.get("/full", follow_redirects=True)
    assert r.status_code == 200 and str(r.url).endswith("/full/work") and "Full version" in r.text
    s = case("14-history-by-tax-id")
    for path in ("/work", "/businesses", "/businesses?find=cabinets", f"/business/{s['business_id']}", "/guide", "/admin", "/insights", "/records", "/admin/quality", f"/s/{s['ref']}", f"/s/{s['ref']}/record", "/policy-system", "/held"):
        r = c.get("/full" + path)
        assert r.status_code == 200, path
        for link in ('href="/', 'action="/', 'src="/'):
            assert not [x for x in r.text.split(link)[1:] if not x.startswith(("full", "static"))], (path, link)
    assert c.get("/businesses").status_code == 404 and c.get("/guide").status_code == 404
    assert "Full version" not in c.get("/work").text
    form = {k: ", ".join(v) if isinstance(v, list) else str(v) for k, v in RULES_FULL.items() if k != "classes"} | {x["id"]: x["stance"] for x in guide_full.CLASSES} | {"C-26": "refer", "note": "Tile claims went up"}
    r = c.post("/full/admin/guide", data=form, follow_redirects=False)
    assert r.headers["location"].startswith("/full/admin")
    g = q("select * from guide_versions order by version desc limit 1")[0]
    assert g["rules"]["classes"] == {"C-26": "refer"} and next(x for x in g["clauses"] if x["id"] == "C-26")["text"].startswith("Refer.")
    q("alter table guide_versions disable trigger user"); q("delete from guide_versions where version>3"); q("alter table guide_versions enable trigger user")


def test_people_who_are_not_demo_logins_must_sign_in_again(full):
    from fastapi.testclient import TestClient

    from app.db import must, q
    from app.main import _new_session, app, cookie
    with edition.use("core"):
        q("insert into users(name,title,email,role,demo) values ('New Person','x','new.person@tarnfield.example','super',false) on conflict do nothing")
        name, token = cookie(), _new_session(must("select * from users where email='new.person@tarnfield.example'"))
    c = TestClient(app)
    c.cookies.set(name, token)
    assert "Sign in" in c.get("/full").text


def test_agents_do_not_accuse_people(full):
    from app import agents, pipeline
    from app.db import q, setting
    load("14-history-by-tax-id")
    s = case("14-history-by-tax-id")
    assert s["stage"] == "done"
    assert agents.accuses("The broker is misrepresenting the safety features") and not agents.accuses("The loss runs do not show the 2024 fire")
    pipeline._apply_new_checks()
    assert setting("checks") and case("14-history-by-tax-id")["stage"] == "done"  # a fair analysis is left alone
    q("update recommendations set review_note='A potential deception.' where submission_id=%s", [s["id"]])
    q("update settings set value='\"older\"' where key='checks'")
    pipeline._apply_new_checks()
    assert case("14-history-by-tax-id")["stage"] == "analyse"
    with edition.use("core"):
        assert not agents.accuses("A potential deception.") and "our own history" not in agents._guide_text([])


def test_a_missing_tax_id_alone_does_not_hold_a_submission(full):
    from app import pipeline
    from app.db import q
    load("01-clean-manufacturer", "02-missing-loss-runs")
    a, b = case("01-clean-manufacturer"), case("02-missing-loss-runs")
    q("update recommendations set outcome='ask_broker'")
    q("update settings set value='\"older\"' where key='checks'")
    pipeline._apply_new_checks()
    assert case("01-clean-manufacturer")["stage"] == "analyse" and case("02-missing-loss-runs")["stage"] == "done", (a, b)
