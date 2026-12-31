"""Email and password sign-in. Passwords are stored only as salted scrypt hashes."""
import hashlib
import hmac
import secrets

MIN_LENGTH = 10
TRIES, MINUTES = 8, 10
WRONG = "That email and password do not match a login."


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    return f"{salt.hex()}${hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1).hex()}"


def matches(password: str, stored: str | None) -> bool:
    # An unknown email still costs one hash, so the answer takes as long as for a real one.
    salt = (stored or "00" * 16 + "$").split("$")[0]
    return hmac.compare_digest(hash_password(password, bytes.fromhex(salt)), stored or "")


def check(email: str, password: str, ip: str) -> tuple[dict | None, str]:
    """-> (the person, "") or (None, why not)"""
    from .db import must, one, q

    email = email.strip().lower()
    who = f"{ip}|{email}"[:300]  # per address, so nobody can lock everyone else out of a shared demo login
    if must(f"select count(*) n from login_failures where who=%s and at > now() - interval '{MINUTES} minutes'", [who])["n"] >= TRIES:
        return None, f"Too many wrong tries. Wait {MINUTES} minutes and try again."
    user = one("select * from users where lower(email)=%s and active", [email])
    if matches(password[:200], user["password_hash"] if user else None) and user:
        q("delete from login_failures where who=%s or at < now() - interval '1 day'", [who])
        return user, ""
    q("insert into login_failures(who) values (%s)", [who])
    return None, WRONG
