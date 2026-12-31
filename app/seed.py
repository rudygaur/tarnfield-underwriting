"""Starting data. Only fills tables that are empty, so it never overwrites real use."""
from psycopg.types.json import Jsonb

from . import edition
from .guide import RULES, RULES_V1, clauses_for
from .guide_full import RULES_FULL, clauses_full
from .db import in_edition
from .logins import hash_password

PEOPLE = [
    ("Maya Okafor", "Underwriting assistant", "maya.okafor@tarnfield.example", "assistant", None),
    ("Tom Reyes", "Underwriter", "tom.reyes@tarnfield.example", "underwriter", 10_000_000),
    ("Elena Marsh", "Senior underwriter", "elena.marsh@tarnfield.example", "underwriter", 25_000_000),
    ("Victor Hale", "Head of Property and Liability", "victor.hale@tarnfield.example", "authority", None),
    ("Sam Whitlock", "Platform administrator", "sam.whitlock@tarnfield.example", "super", None),
]
# Shared demo logins. They are public on purpose (see the README), so they protect nothing real.
DEMO_LOGINS = {
    "maya.okafor@tarnfield.example": "quarry-harbor-338",
    "tom.reyes@tarnfield.example": "meadow-saddle-783",
    "elena.marsh@tarnfield.example": "anchor-willow-229",
    "victor.hale@tarnfield.example": "lantern-falcon-899",
    "sam.whitlock@tarnfield.example": "granite-orchard-787",
}
BROKERS = [
    ("Harbor & Pine Insurance Brokers", "harborpine.example"),
    ("Caldwell Risk Partners", "caldwellrisk.example"),
    ("Northgate Commercial Brokerage", "northgatebrokers.example"),
    ("Sable Creek Agency", "sablecreek.example"),
]
POLICIES = [
    ("TCP-204418", "Delmont Cold Storage LLC", "OH", "Property", "2025-03-01", "2026-03-01", "Lapsed", "Left for a lower premium. No claims."),
    ("TCG-198220", "Ridgeway Contracting Inc", "PA", "General liability", "2022-06-01", "2023-06-01", "Cancelled", "Cancelled for unreported subcontracted roofing work."),
    ("TCP-211903", "Fenwick Paper Converting Co", "IN", "Property", "2026-05-15", "2027-05-15", "In force", ""),
]


# What the full version already knows about two businesses. Invented, like everything else.
PAST = [
    ("005529041", "Brightwater Cabinets LLC",
     [("2022-03-01", "policy", "Policy TCP-187733, property", "quoted", "Sable Creek Agency", 4_100_000, "One-year property policy."),
      ("2024-11-18", "submission", "Application for property and liability", "declined", "Sable Creek Agency", 4_600_000, "Two fires in two years and no spark detection on the dust collector.")],
     [("2023-08-14", "Fire in the dust collector", 164_000, "Loss runs from 2024"), ("2024-03-05", "Fire at the spray booth", 88_500, "Loss runs from 2024")]),
    ("004417283", "Marlowe Tile Supply Inc",
     [("2019-05-01", "policy", "Policy TCP-160244, property", "left", "Caldwell Risk Partners", 5_200_000, "Two years with us, no claims. Left for a lower premium in 2021.")], []),
]


def seed(c):
    def fill(table: str, sql: str, rows):
        table, sql = in_edition(table), in_edition(sql)
        if c.execute(f"select 1 from {table} limit 1").fetchone() is None:
            for r in rows:
                c.execute(sql, r)

    fill("users", "insert into users(name,title,email,role,tiv_limit) values (%s,%s,%s,%s,%s)", PEOPLE)
    for email, password in DEMO_LOGINS.items():
        if c.execute("select 1 from users where email=%s and password_hash is null", [email]).fetchone():
            c.execute("update users set password_hash=%s, demo=true where email=%s", [hash_password(password), email])
    fill("brokers", "insert into brokers(name,domain) values (%s,%s)", BROKERS)
    insert_guide = "insert into guide_versions(version,published_at,note,rules,clauses) values (%s,%s,%s,%s,%s)"
    if edition.full():
        fill("guide_versions", insert_guide, [(3, "2026-12-31", "The fuller guide: property, liability, submission and type of business clauses.", Jsonb(RULES_FULL), Jsonb(clauses_full(RULES_FULL)))])
    fill("guide_versions", insert_guide, [
        (1, "2026-01-05", "First version", Jsonb(RULES_V1), Jsonb(clauses_for(RULES_V1))),
        (2, "2026-09-14", "Loss runs must be valued within 90 days. Louisiana added to excluded states.", Jsonb(RULES), Jsonb(clauses_for(RULES))),
    ])
    fill("policy_system.policies", "insert into policy_system.policies values (%s,%s,%s,%s,%s,%s,%s,%s)", POLICIES)
    if edition.full():
        if c.execute("select 1 from businesses limit 1").fetchone() is None:
            for tax, name, records, claims in PAST:
                b = c.execute("insert into businesses(tax_id,name) values (%s,%s) returning id", [tax, name]).fetchone()["id"]
                for r in records:
                    c.execute("insert into past_records(business_id,on_date,kind,title,outcome,broker,insured_value,detail) values (%s,%s,%s,%s,%s,%s,%s,%s)", [b, *r])
                for x in claims:
                    c.execute("insert into past_claims(business_id,loss_date,description,amount,source) values (%s,%s,%s,%s,%s)", [b, *x])
        if c.execute("select to_regclass('tarnfield.settings') t").fetchone()["t"]:  # both versions read the same inbox
            c.execute("insert into settings(key,value) select key,value from tarnfield.settings where key='inbox_address' on conflict (key) do nothing")
