from datetime import date

from app.guide import RULES
from app.rules import address_key, allowed_outcomes, check_rules, name_key, num, total_value

LOC = {"address": "1 Main St", "state": "OH", "construction": "Masonry", "year_built": 1999, "occupancy": "Office", "sprinklered": True, "building_value": 5e6, "contents_value": 3e6, "other_value": 0}
VALUES = {"insured_name": "A", "operations": "Metal parts", "revenue": "20000000", "subcontracted_cost": "0", "signed_by": "B", "state": "OH", "application_tiv": "8000000", "gl_occurrence_limit": "1000000", "loss_run_valuation_date": "2026-12-01", "loss_run_years": "2022-2026"}
ALL = {"application", "schedule", "loss_runs"}


def run(values={}, locs=None, claims=(), kinds=ALL, **kw):
    return check_rules({**VALUES, **values}, [LOC] if locs is None else locs, list(claims), kinds, date(2026, 12, 31), RULES, 25_000_000, **kw)


def titles(fs):
    return " | ".join(f["title"] for f in fs)


def test_clean_submission_can_be_quoted():
    assert run() == [] and "quote" in allowed_outcomes([])


def test_missing_loss_runs_block_a_quote():
    f = run(kinds={"application", "schedule"})
    assert "claims history" in titles(f) and "quote" not in allowed_outcomes(f)


def test_loss_runs_age_and_years():
    assert "out of date" in titles(run({"loss_run_valuation_date": "2026-09-30"}))
    assert "out of date" not in titles(run({"loss_run_valuation_date": "2026-10-02"}))
    assert "Not enough years" in titles(run({"loss_run_years": "2024-2026"}))


def test_values_tolerance_is_two_percent():
    assert "disagree" not in titles(run({"application_tiv": "8160000"}))
    assert "disagree" in titles(run({"application_tiv": "8200000"}))


def test_excluded_work_and_states_mean_decline():
    assert allowed_outcomes(run({"operations": "Fireworks displays"})) == ["decline"]
    assert allowed_outcomes(run({"state": "LA"})) == ["decline"]


def test_above_every_underwriter_must_be_referred():
    f = run({"application_tiv": "26000000"}, [{**LOC, "building_value": 23e6}])
    assert "Needs higher authority" in titles(f) and "quote" not in allowed_outcomes(f)


def test_one_large_loss_may_still_be_quoted_but_many_may_not():
    big = [{"paid": 600_000, "reserved": 0}]
    assert "quote" in allowed_outcomes(run(claims=big))
    assert "quote" not in allowed_outcomes(run(claims=[{"paid": 1, "reserved": 0}] * 6))


def test_frame_old_and_duplicate():
    assert "frame" in titles(run(locs=[{**LOC, "construction": "Frame", "sprinklered": False}]))
    assert "Older building" in titles(run(locs=[{**LOC, "year_built": 1948}]))
    assert "Older building" not in titles(run(locs=[{**LOC, "year_built": 1948}], other_text="Roof replaced 2019"))
    assert "Same business" in titles(run(duplicates=[{"ref": "TCI-1", "insured": "A", "broker_name": "B", "broker_email": ""}]))


def test_helpers():
    assert (num("$8.6 million"), num("1,200"), num("n/a")) == (8_600_000, 1200, None)
    assert name_key("Larkfield Precision Components, Inc.") == name_key("LARKFIELD PRECISION COMPONENTS")
    assert address_key("1180 Foundry Road, Dayton") == address_key("1180 Foundry Rd Dayton")
    assert total_value({"total_insured_value": "5"}, [LOC]) == 5
