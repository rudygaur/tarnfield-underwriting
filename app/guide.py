"""The appetite guide: numbers that code enforces, and clauses that agents cite. Invented for this project."""

RULES = {
    "excluded_states": ["FL", "LA", "AK", "HI"],
    "excluded_operations": ["fireworks", "explosives", "pyrotechnic", "cannabis", "nightclub", "amusement park", "roofing contractor", "roof installation"],
    "min_revenue": 5_000_000, "max_revenue": 250_000_000,
    "max_location_tiv": 30_000_000, "max_total_tiv": 100_000_000,
    "loss_run_years": 5, "loss_run_max_age_days": 90,
    "max_claims": 5, "max_incurred": 500_000,
    "frame_unsprinklered_max": 5_000_000,
    "old_building_year": 1960,
    "schedule_tolerance_pct": 2,
    "max_gl_occurrence": 1_000_000,
}
RULES_V1 = {**RULES, "excluded_states": ["FL", "AK", "HI"], "loss_run_max_age_days": 180}
LABELS = {
    "excluded_states": "Excluded states", "excluded_operations": "Excluded operations",
    "min_revenue": "Lowest annual revenue", "max_revenue": "Highest annual revenue",
    "max_location_tiv": "Most insured value at one location", "max_total_tiv": "Most insured value in total",
    "loss_run_years": "Years of claims history needed", "loss_run_max_age_days": "Oldest claims history accepted (days)",
    "max_claims": "Most claims before referring", "max_incurred": "Most claims cost before referring",
    "frame_unsprinklered_max": "Most value in a frame building without sprinklers", "old_building_year": "Buildings older than this year need update dates",
    "schedule_tolerance_pct": "Allowed difference between schedule and application (%)", "max_gl_occurrence": "Highest liability limit per occurrence",
}


def money(n) -> str:
    return "unknown" if n is None else f"${round(n):,}"


def clauses_for(r: dict) -> list[dict]:
    """Clause wording follows the numbers, so a published guide can never say one thing and enforce another."""
    def c(id, title, by, text):
        return {"id": id, "title": title, "by": by, "text": text}
    return [
        c("G-1", "Territory", "code", f"We do not write locations in {', '.join(r['excluded_states'])}. Decline if the business is based there or most of its value is there."),
        c("G-2", "Excluded operations", "code", f"We do not write: {', '.join(r['excluded_operations'])}. Decline."),
        c("G-3", "Size of business", "code", f"Annual revenue from {money(r['min_revenue'])} to {money(r['max_revenue'])}. Outside this range, refer."),
        c("G-4", "Insured value", "code", f"No more than {money(r['max_location_tiv'])} at one location or {money(r['max_total_tiv'])} in total. Above either, refer."),
        c("G-5", "Claims history required", "code", f"Loss runs for the last {r['loss_run_years']} years, valued within {r['loss_run_max_age_days']} days of the submission. Without them, ask the broker before deciding."),
        c("G-6", "Claims experience", "code", f"More than {r['max_claims']} claims, or more than {money(r['max_incurred'])} incurred, over the period: refer, unless G-11 applies."),
        c("G-7", "Frame construction", "code", f"Frame buildings without sprinklers above {money(r['frame_unsprinklered_max'])} of value: refer."),
        c("G-8", "Older buildings", "code", f"Buildings from before {r['old_building_year']}: ask for the dates of roof, wiring, plumbing and heating updates if the file does not give them."),
        c("G-9", "Class code matches the work", "agent", "The class code and described operations must match what the business actually does, including subcontracted work. If documents disagree, do not recommend a quote until it is explained."),
        c("G-10", "Values agree", "code", f"The schedule of values and the application must agree within {r['schedule_tolerance_pct']}%. If not, ask the broker which is right."),
        c("G-11", "One large, explained loss", "agent", "A single large loss may still be quoted if the cause is explained, the fix is documented, and there is no pattern of similar losses. Say clearly what evidence supports this."),
        c("G-12", "Liability limits", "code", f"General liability up to {money(r['max_gl_occurrence'])} per occurrence. Higher limits: refer."),
    ]
