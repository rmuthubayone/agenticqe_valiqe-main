"""
Identity providers: who checks a person's password.

auth.py keeps users, sessions and permissions; a provider only says whether a
name and password are right. Today: LocalProvider (portal accounts, salted
PBKDF2-SHA256, 600,000 rounds - a password kept with fewer is hashed again at
its next sign-in; passwords are never stored or logged). The
company sign-in (OpenID Connect) is oidc.py, with its own redirect routes; users
it creates carry source "oidc" and have no password here.

Usage:
    local = LocalProvider()
    record = local.new_secret("a long password")      # {"salt", "hash"}
    local.verify(record, "a long password")          # True
"""

import hashlib
import hmac
import secrets

ROUNDS = 600_000
OLD_ROUNDS = 200_000          # records written before the rounds were kept with them


class LocalProvider:
    name = "local"

    @staticmethod
    def _hash(password, salt, rounds=ROUNDS):
        return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), int(rounds)).hex()

    def new_secret(self, password):
        salt = secrets.token_hex(16)
        return {"salt": salt, "hash": self._hash(password, salt), "rounds": ROUNDS}

    def verify(self, record, password):
        if not record or not isinstance(password, str) or not record.get("salt"):
            return False
        rounds = record.get("rounds") or OLD_ROUNDS
        return hmac.compare_digest(self._hash(password, record["salt"], rounds), record.get("hash") or "")

    def needs_rehash(self, record):
        """Kept with fewer rounds than today's: hash it again (at a sign-in, when the password is known)."""
        return bool(record) and int(record.get("rounds") or OLD_ROUNDS) < ROUNDS
