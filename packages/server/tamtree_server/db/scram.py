"""SCRAM-SHA-256 password verifiers, computed here instead of by Postgres.

`ALTER ROLE ... PASSWORD '<secret>'` cannot take a bind parameter, so whatever
goes in the literal is part of the statement text, and Postgres can record
statement text: `log_statement = 'ddl'` writes it to the server log, and
`pg_stat_statements` may keep it. Sent a plaintext password, that is the
password. Sent a SCRAM verifier, Postgres stores it as is, and only the verifier
can reach a log: it lets the server check a login, not log in.

The format is Postgres's own (`SCRAM-SHA-256$<iterations>:<salt>$<StoredKey>:
<ServerKey>`, RFC 5802 and RFC 7677), and the password is normalized the way
the server normalizes it at login (`saslprep`), so the two always agree.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import stringprep
import unicodedata

# Postgres's default `scram_iterations`.
ITERATIONS = 4096
SALT_BYTES = 16

_PROHIBITED = (
    stringprep.in_table_c12,
    stringprep.in_table_c21,
    stringprep.in_table_c22,
    stringprep.in_table_c3,
    stringprep.in_table_c4,
    stringprep.in_table_c5,
    stringprep.in_table_c6,
    stringprep.in_table_c7,
    stringprep.in_table_c8,
    stringprep.in_table_c9,
    stringprep.in_table_a1,  # unassigned code points: stored strings may not use them
)


def saslprep(password: str) -> bytes:
    """The bytes Postgres hashes for `password` (its `pg_saslprep` rules).

    Pure ASCII is used as is. Otherwise RFC 4013: map non-ASCII spaces to a
    space and drop characters commonly mapped to nothing, normalize to NFKC,
    then check for prohibited characters and mixed text direction. When that
    check fails Postgres uses the password's raw UTF-8 bytes, and so does this.
    """
    raw = password.encode("utf-8")
    if password.isascii():
        return raw
    mapped = "".join(
        " " if stringprep.in_table_c12(ch) else ch
        for ch in password
        if not stringprep.in_table_b1(ch)
    )
    normalized = unicodedata.ucd_3_2_0.normalize("NFKC", mapped)
    if not normalized or any(check(ch) for ch in normalized for check in _PROHIBITED):
        return raw
    if any(stringprep.in_table_d1(ch) for ch in normalized):
        if any(stringprep.in_table_d2(ch) for ch in normalized):
            return raw
        if not (stringprep.in_table_d1(normalized[0]) and stringprep.in_table_d1(normalized[-1])):
            return raw
    return normalized.encode("utf-8")


def _hmac(key: bytes, message: bytes) -> bytes:
    return hmac.new(key, message, hashlib.sha256).digest()


def scram_sha_256_verifier(
    password: str, *, salt: bytes | None = None, iterations: int = ITERATIONS
) -> str:
    """A Postgres SCRAM-SHA-256 verifier for `password`, with a fresh random salt."""
    salt = os.urandom(SALT_BYTES) if salt is None else salt
    salted = hashlib.pbkdf2_hmac("sha256", saslprep(password), salt, iterations)
    stored_key = hashlib.sha256(_hmac(salted, b"Client Key")).digest()
    server_key = _hmac(salted, b"Server Key")

    def b64(data: bytes) -> str:
        return base64.b64encode(data).decode("ascii")

    return f"SCRAM-SHA-256${iterations}:{b64(salt)}${b64(stored_key)}:{b64(server_key)}"
