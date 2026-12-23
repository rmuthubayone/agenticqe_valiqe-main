"""
Two-step sign-in with an authenticator app (GAP-25): time-based one-time codes (TOTP, RFC 6238: HMAC-SHA1,
6 digits, 30 seconds), as every common authenticator app makes them, and one-time recovery codes.

auth.py keeps who uses it (users.json "mfa": true) and asks for a code at sign-in; the secrets live in
data/mfa.secrets.json (git-ignored as every *.secrets.json):
    {user: {"secret": base32, "pending": base32 (set up, not yet confirmed), "recovery": [sha256 of a code],
            "last_step": the time step of the last code used (a code works once)}}

Usage:
    secret = new_secret()
    uri(secret, "ann")                      # otpauth://totp/... for the app (a link or typed key)
    step = check(secret, "123456")          # the matching time step, or None
"""

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote

STEP_S = 30
DIGITS = 6
WINDOW = 1                 # a code of the step before or after also counts (clocks drift)
RECOVERY_CODES = 10
ISSUER = "BayOne VALIQE"


def new_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _key(secret):
    s = str(secret).strip().replace(" ", "").upper()
    return base64.b32decode(s + "=" * (-len(s) % 8))


def code_at(secret, step):
    digest = hmac.new(_key(secret), struct.pack(">Q", int(step)), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(number % 10 ** DIGITS).zfill(DIGITS)


def now_step(now=None):
    return int((time.time() if now is None else now) // STEP_S)


def check(secret, code, now=None, after_step=None):
    """The time step whose code this is (within WINDOW), None when it is not; a step not after after_step (a code
    already used) does not count."""
    code = str(code or "").strip().replace(" ", "")
    if not secret or not code.isdigit() or len(code) != DIGITS:
        return None
    here = now_step(now)
    for step in range(here - WINDOW, here + WINDOW + 1):
        if after_step is not None and step <= after_step:
            continue
        if hmac.compare_digest(code_at(secret, step), code):
            return step
    return None


def uri(secret, name, issuer=ISSUER):
    label = quote(f"{issuer}:{name}")
    return f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer)}&algorithm=SHA1&digits={DIGITS}&period={STEP_S}"


def recovery_codes(n=RECOVERY_CODES):
    """New one-time recovery codes as the person sees them (xxxxx-xxxxx)."""
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    return ["-".join("".join(secrets.choice(alphabet) for _ in range(5)) for _ in range(2)) for _ in range(n)]


def hash_code(code):
    return hashlib.sha256(str(code or "").strip().lower().replace(" ", "").encode("utf-8")).hexdigest()
