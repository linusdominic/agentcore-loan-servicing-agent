from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any

import jwt
import pytest

from servicing.identity import AuthError, JwtVerifier, bearer_token
from tests.unit.fakes import AUDIENCE, DISCOVERY_URL, ISSUER, JWKS_URL, TokenFactory


@pytest.fixture
def verifier(issuer: TokenFactory) -> JwtVerifier:
    return JwtVerifier(DISCOVERY_URL, [AUDIENCE], fetch=issuer.fetch)


def reason(verifier: JwtVerifier, token: str) -> str:
    with pytest.raises(AuthError) as caught:
        verifier.verify(token)
    return caught.value.reason


def test_valid_token(verifier: JwtVerifier, issuer: TokenFactory) -> None:
    principal = verifier.verify(issuer.token(role="borrower", borrower_id="B-1001", subject="user-9"))
    assert (principal.subject, principal.role, principal.borrower_id) == ("user-9", "borrower", "B-1001")
    assert principal.tags()["custom:borrower_id"] == "B-1001" and principal.tags()["sub"] == "user-9"
    assert "custom:" not in repr(principal) and "exp" not in repr(principal), "raw claims stay out of logs"


def test_staff_token_has_no_borrower_id(verifier: JwtVerifier, issuer: TokenFactory) -> None:
    principal = verifier.verify(issuer.token(role="servicing_rep", borrower_id=None))
    assert principal.role == "servicing_rep" and principal.borrower_id is None
    assert "custom:borrower_id" not in principal.tags()


def test_tags_are_scalar_claims_as_strings(verifier: JwtVerifier, issuer: TokenFactory) -> None:
    extra: dict[str, Any] = {"cognito:groups": ["a", "b"], "email_verified": True}
    tags = verifier.verify(issuer.token(**extra)).tags()
    assert "cognito:groups" not in tags and tags["email_verified"] == "true" and tags["exp"].isdigit()


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"exp": int(time.time()) - 1}, "token_expired"),
        ({"aud": "another-client"}, "wrong_audience"),
        ({"iss": "https://issuer.test/pool-2"}, "wrong_issuer"),
        ({"token_use": "access"}, "wrong_token_use"),
        ({"custom:role": None}, "missing_role"),
        ({"custom:role": "admin"}, "missing_role"),
        ({"custom:borrower_id": None}, "missing_borrower_id"),
        ({"aud": None}, "missing_claim"),
        ({"sub": None}, "missing_claim"),
        ({"exp": None}, "missing_claim"),
    ],
)
def test_rejected_claims(verifier: JwtVerifier, issuer: TokenFactory, changes: dict[str, Any], expected: str) -> None:
    assert reason(verifier, issuer.token(**changes)) == expected


def test_changed_payload_fails_the_signature_check(verifier: JwtVerifier, issuer: TokenFactory) -> None:
    header, payload, signature = issuer.token(borrower_id="B-3003").split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    claims["custom:borrower_id"] = "B-1001"
    forged = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    assert reason(verifier, f"{header}.{forged}.{signature}") == "bad_signature"


def test_token_signed_by_another_key_with_the_same_key_id(verifier: JwtVerifier) -> None:
    assert reason(verifier, TokenFactory(key_id="key-1").token()) == "bad_signature"


def test_unknown_key_id_refreshes_once_then_rejects(issuer: TokenFactory) -> None:
    verifier = JwtVerifier(DISCOVERY_URL, [AUDIENCE], fetch=issuer.fetch)
    issuer.fetches.clear()
    stranger = TokenFactory(key_id="key-from-elsewhere")
    assert reason(verifier, stranger.token()) == "unknown_signing_key"
    assert reason(verifier, stranger.token()) == "unknown_signing_key"
    # One discovery fetch and one key fetch. The second unknown key id does not fetch again.
    assert issuer.fetches == [DISCOVERY_URL, JWKS_URL]


def test_keys_are_cached_between_requests(issuer: TokenFactory) -> None:
    verifier = JwtVerifier(DISCOVERY_URL, [AUDIENCE], fetch=issuer.fetch)
    issuer.fetches.clear()
    for _ in range(5):
        verifier.verify(issuer.token())
    assert issuer.fetches == [DISCOVERY_URL, JWKS_URL]


@pytest.mark.parametrize("algorithm", ["none", "HS256"])
def test_only_rs256_is_accepted(verifier: JwtVerifier, issuer: TokenFactory, algorithm: str) -> None:
    claims = jwt.decode(issuer.token(), options={"verify_signature": False})
    if algorithm == "none":
        forged = jwt.encode(claims, key="", algorithm="none", headers={"kid": issuer.key_id})
    else:
        # The classic confusion attack: sign with HMAC, using the public key as the secret.
        def encode(value: dict[str, Any]) -> str:
            return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

        signing_input = f"{encode({'alg': 'HS256', 'typ': 'JWT', 'kid': issuer.key_id})}.{encode(claims)}"
        secret = json.dumps(issuer.jwks()["keys"][0]).encode()
        signature = hmac.new(secret, signing_input.encode(), hashlib.sha256).digest()
        forged = f"{signing_input}.{base64.urlsafe_b64encode(signature).rstrip(b'=').decode()}"
    assert reason(verifier, forged) == "malformed_token"


@pytest.mark.parametrize("token", ["", "abc", "a.b.c", "....", "eyJhbGciOiJSUzI1NiJ9.e30.sig"])
def test_garbage_is_malformed(verifier: JwtVerifier, token: str) -> None:
    assert reason(verifier, token) == "malformed_token"


def test_issuer_outage_is_reported_as_such() -> None:
    def down(url: str) -> dict[str, Any]:
        raise ConnectionError(url)

    verifier = JwtVerifier(DISCOVERY_URL, [AUDIENCE], fetch=down)
    assert reason(verifier, TokenFactory().token()) == "issuer_unavailable"


def test_issuer_comes_from_the_discovery_document(issuer: TokenFactory) -> None:
    assert JwtVerifier(DISCOVERY_URL, [AUDIENCE], fetch=issuer.fetch).verify(issuer.token()).claims["iss"] == ISSUER
    with pytest.raises(ValueError, match="audience"):
        JwtVerifier(DISCOVERY_URL, [], fetch=issuer.fetch)


@pytest.mark.parametrize(
    ("header", "expected"),
    [(None, "missing_token"), ("", "missing_token"), ("Basic abc", "malformed_token"), ("Bearer ", "malformed_token")],
)
def test_bearer_header_parsing(header: str | None, expected: str) -> None:
    with pytest.raises(AuthError) as caught:
        bearer_token(header)
    assert caught.value.reason == expected


def test_bearer_header_is_case_insensitive() -> None:
    assert bearer_token("bearer abc.def.ghi") == "abc.def.ghi"
    assert bearer_token("Bearer   abc ") == "abc"
