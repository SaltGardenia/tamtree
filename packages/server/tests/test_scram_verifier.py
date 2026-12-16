"""The SCRAM-SHA-256 verifier `tamtree db provision-roles` sends instead of a
plaintext password. Checked against the published RFC 7677 exchange, so a
verifier this writes is one Postgres accepts a real login against."""

import base64
import hashlib
import hmac

import pytest
from tamtree_server.db.scram import saslprep, scram_sha_256_verifier

# RFC 7677 section 3: user "user", password "pencil".
_SALT = base64.b64decode("W22ZaJ0SNY7soEsUEjb6gQ==")
_NONCE = "rOprNGfwEbeRWgbNEkqO%hvYDpWUa2RaTCAfuxFIlj)hNlF$k0"
_AUTH_MESSAGE = (
    f"n=user,r=rOprNGfwEbeRWgbNEkqO,r={_NONCE},s=W22ZaJ0SNY7soEsUEjb6gQ==,i=4096,c=biws,r={_NONCE}"
).encode()
_CLIENT_PROOF = base64.b64decode("dHzbZapWIk4jUhN+Ute9ytag9zjfMHgsqmmiz7AndVQ=")
_SERVER_SIGNATURE = base64.b64decode("6rriTRBi23WpRR/wtup+mMhUZUn/dB5nLTJRsjl95G4=")


def _sign(key: bytes, message: bytes) -> bytes:
    return hmac.new(key, message, hashlib.sha256).digest()


def test_verifier_checks_the_rfc_7677_login() -> None:
    verifier = scram_sha_256_verifier("pencil", salt=_SALT)

    method, rest = verifier.split("$", 1)
    params, keys = rest.split("$")
    iterations, salt = params.split(":")
    stored_key, server_key = (base64.b64decode(part) for part in keys.split(":"))
    assert method == "SCRAM-SHA-256"
    assert iterations == "4096"
    assert base64.b64decode(salt) == _SALT

    # The server side of the exchange, from the stored verifier only: the
    # client's proof recovers a ClientKey that hashes to StoredKey, and
    # ServerKey signs the message as the RFC's server did.
    client_key = bytes(
        a ^ b for a, b in zip(_CLIENT_PROOF, _sign(stored_key, _AUTH_MESSAGE), strict=True)
    )
    assert hashlib.sha256(client_key).digest() == stored_key
    assert _sign(server_key, _AUTH_MESSAGE) == _SERVER_SIGNATURE


def test_verifier_never_contains_the_password_or_a_quote() -> None:
    password = "s3cret-'quoted'-password"
    verifier = scram_sha_256_verifier(password)
    assert password not in verifier
    assert "'" not in verifier


def test_each_verifier_gets_a_fresh_salt() -> None:
    assert scram_sha_256_verifier("pencil") != scram_sha_256_verifier("pencil")


@pytest.mark.parametrize(
    ("password", "prepared"),
    [
        # RFC 4013 section 3 examples.
        ("I\u00adX", "IX"),  # soft hyphen mapped to nothing
        ("user", "user"),
        ("USER", "USER"),
        ("\u00aa", "a"),  # NFKC
        ("\u2168", "IX"),  # NFKC
        ("a\u00a0b", "a b"),  # non-ASCII space mapped to a space
        # Prohibited or mixed-direction: Postgres falls back to the raw bytes.
        ("\u0007", "\u0007"),
        ("\u06271", "\u06271"),
    ],
)
def test_saslprep_matches_postgres(password: str, prepared: str) -> None:
    assert saslprep(password) == prepared.encode("utf-8")
