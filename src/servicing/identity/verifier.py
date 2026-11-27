"""Verify Cognito ID tokens.

The verifier is given an OIDC discovery URL and the audiences it accepts, which are the
same two settings an AgentCore JWT authorizer takes. It reads the issuer and the key
set location from the discovery document, so the code is the same against a Cognito
user pool in AWS and against the emulator's.

A token is accepted only if all of these hold: RS256 signature by a key the issuer
publishes, issuer equal to the discovery document's, audience in the allowed list,
not expired, `token_use` equal to "id", and a subject present. Everything else is an
`AuthError` with a reason code and no detail about why beyond that.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
import jwt

ROLE_CLAIM = "custom:role"
BORROWER_CLAIM = "custom:borrower_id"
ROLES = frozenset({"borrower", "servicing_rep", "hardship_specialist"})
JWKS_TTL_SECONDS = 600
JWKS_MIN_REFRESH_SECONDS = 10

Fetch = Callable[[str], dict[str, Any]]


class AuthError(Exception):
    """The request has no usable identity. `reason` is safe to return to the caller."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Principal:
    subject: str
    role: str
    borrower_id: str | None
    claims: dict[str, Any] = field(repr=False)

    def tags(self) -> dict[str, str]:
        """Scalar claims as strings: what a policy can read with `principal.getTag`."""
        return {
            name: str(value).lower() if isinstance(value, bool) else str(value)
            for name, value in self.claims.items()
            if isinstance(value, str | int | bool)
        }


def bearer_token(header_value: str | None) -> str:
    if not header_value:
        raise AuthError("missing_token")
    scheme, _, token = header_value.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise AuthError("malformed_token")
    return token.strip()


def _http_get_json(url: str) -> dict[str, Any]:
    response = httpx.get(url, timeout=5.0)
    response.raise_for_status()
    document: dict[str, Any] = response.json()
    return document


class JwtVerifier:
    def __init__(
        self,
        discovery_url: str,
        allowed_audiences: list[str],
        fetch: Fetch = _http_get_json,
    ) -> None:
        if not allowed_audiences:
            raise ValueError("at least one allowed audience is required")
        self._discovery_url = discovery_url
        self._audiences = list(allowed_audiences)
        self._fetch = fetch
        self._lock = threading.Lock()
        self._issuer: str | None = None
        self._jwks_uri: str | None = None
        self._keys: dict[str, Any] = {}
        self._keys_fetched_at = 0.0

    def _load_keys(self, force: bool) -> None:
        with self._lock:
            age = time.monotonic() - self._keys_fetched_at
            if self._keys and not force and age < JWKS_TTL_SECONDS:
                return
            if self._keys and force and age < JWKS_MIN_REFRESH_SECONDS:
                return  # an unknown key id is not a reason to hammer the issuer
            if self._issuer is None or self._jwks_uri is None:
                discovery = self._fetch(self._discovery_url)
                self._issuer, self._jwks_uri = (
                    discovery["issuer"],
                    discovery["jwks_uri"],
                )
            key_set = jwt.PyJWKSet.from_dict(self._fetch(self._jwks_uri))
            self._keys = {key.key_id: key for key in key_set.keys if key.key_id}
            self._keys_fetched_at = time.monotonic()

    def _signing_key(self, key_id: str) -> Any:
        self._load_keys(force=False)
        if key_id not in self._keys:
            self._load_keys(force=True)
        if key_id not in self._keys:
            raise AuthError("unknown_signing_key")
        return self._keys[key_id]

    def verify(self, token: str) -> Principal:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise AuthError("malformed_token") from None
        if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
            raise AuthError("malformed_token")
        try:
            key = self._signing_key(header["kid"])
        except AuthError:
            raise
        except Exception:
            raise AuthError("issuer_unavailable") from None
        try:
            claims: dict[str, Any] = jwt.decode(
                token,
                key=key.key,
                algorithms=["RS256"],
                audience=self._audiences,
                issuer=self._issuer,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except jwt.ExpiredSignatureError:
            raise AuthError("token_expired") from None
        except jwt.InvalidAudienceError:
            raise AuthError("wrong_audience") from None
        except jwt.InvalidIssuerError:
            raise AuthError("wrong_issuer") from None
        except jwt.InvalidSignatureError:
            raise AuthError("bad_signature") from None
        except jwt.MissingRequiredClaimError:
            raise AuthError("missing_claim") from None
        except jwt.PyJWTError:
            raise AuthError("malformed_token") from None

        if claims.get("token_use") != "id":
            raise AuthError("wrong_token_use")
        role = claims.get(ROLE_CLAIM)
        if role not in ROLES:
            raise AuthError("missing_role")
        borrower_id = claims.get(BORROWER_CLAIM)
        if role == "borrower" and not isinstance(borrower_id, str):
            raise AuthError("missing_borrower_id")
        return Principal(
            subject=str(claims["sub"]),
            role=str(role),
            borrower_id=borrower_id if isinstance(borrower_id, str) else None,
            claims=claims,
        )
