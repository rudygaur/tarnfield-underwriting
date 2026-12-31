"""Starting data. Only fills tables that are empty, so it never overwrites real use."""
from psycopg.types.json import Jsonb

from .guide import RULES, RULES_V1, clauses_for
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


def seed(c):
    def fill(table: str, sql: str, rows):
        if c.execute(f"select 1 from {table} limit 1").fetchone() is None:
            for r in rows:
                c.execute(sql, r)

    fill("users", "insert into users(name,title,email,role,tiv_limit) values (%s,%s,%s,%s,%s)", PEOPLE)
    for email, password in DEMO_LOGINS.items():
        if c.execute("select 1 from users where email=%s and password_hash is null", [email]).fetchone():
            c.execute("update users set password_hash=%s, demo=true where email=%s", [hash_password(password), email])
    fill("brokers", "insert into brokers(name,domain) values (%s,%s)", BROKERS)
    fill("guide_versions", "insert into guide_versions(version,published_at,note,rules,clauses) values (%s,%s,%s,%s,%s)", [
        (1, "2026-01-05", "First version", Jsonb(RULES_V1), Jsonb(clauses_for(RULES_V1))),
        (2, "2026-09-14", "Loss runs must be valued within 90 days. Louisiana added to excluded states.", Jsonb(RULES), Jsonb(clauses_for(RULES))),
    ])
    fill("policy_system.policies", "insert into policy_system.policies values (%s,%s,%s,%s,%s,%s,%s,%s)", POLICIES)
