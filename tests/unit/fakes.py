"""In-memory stand-ins for the things the unit tests do not want to reach over a network."""

from __future__ import annotations

import copy
import time
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from servicing.memory.base import Turn, check_preference
from servicing.tools.store import ApproveOutcome, Item

ISSUER = "https://issuer.test/pool-1"
DISCOVERY_URL = f"{ISSUER}/.well-known/openid-configuration"
JWKS_URL = f"{ISSUER}/.well-known/jwks.json"
AUDIENCE = "client-under-test"


class InMemoryStore:
    """The tools' `Store`, with the same conditional-write behaviour as the DynamoDB one."""

    def __init__(self, loans: list[Item] | None = None, payments: list[Item] | None = None) -> None:
        self.loans = {(loan["borrower_id"], loan["loan_id"]): copy.deepcopy(loan) for loan in loans or []}
        self.payments = {(row["borrower_id"], row["payment_id"]): copy.deepcopy(row) for row in payments or []}
        self.hardship: dict[tuple[str, str], Item] = {}

    def list_loans(self, borrower_id: str) -> list[Item]:
        return [copy.deepcopy(loan) for (borrower, _), loan in self.loans.items() if borrower == borrower_id]

    def get_loan(self, borrower_id: str, loan_id: str) -> Item | None:
        return copy.deepcopy(self.loans.get((borrower_id, loan_id)))

    def list_payments(self, borrower_id: str, loan_id: str) -> list[Item]:
        return [
            copy.deepcopy(row)
            for (borrower, payment_id), row in self.payments.items()
            if borrower == borrower_id and payment_id.startswith(f"{loan_id}#")
        ]

    def get_payment(self, borrower_id: str, payment_id: str) -> Item | None:
        return copy.deepcopy(self.payments.get((borrower_id, payment_id)))

    def put_payment_if_absent(self, payment: Item) -> bool:
        key = (payment["borrower_id"], payment["payment_id"])
        if key in self.payments:
            return False
        self.payments[key] = copy.deepcopy(payment)
        return True

    def get_hardship(self, borrower_id: str, request_id: str) -> Item | None:
        return copy.deepcopy(self.hardship.get((borrower_id, request_id)))

    def list_hardship(self, borrower_id: str) -> list[Item]:
        return [copy.deepcopy(row) for (borrower, _), row in self.hardship.items() if borrower == borrower_id]

    def put_hardship_if_absent(self, request: Item) -> bool:
        key = (request["borrower_id"], request["request_id"])
        if key in self.hardship:
            return False
        self.hardship[key] = copy.deepcopy(request)
        return True

    def approve_hardship(self, borrower_id: str, request_id: str, approver_id: str, approved_at: str) -> ApproveOutcome:
        request = self.hardship.get((borrower_id, request_id))
        if request is None:
            return "not_found"
        if request["status"] != "pending":
            return "not_pending"
        loan = self.loans.get((borrower_id, request["loan_id"]))
        if loan is None or loan["status"] == "paid_off":
            return "loan_closed"
        request.update(status="approved", approved_by=approver_id, approved_at=approved_at)
        loan.update(
            status="hardship_plan",
            hardship_plan={"request_id": request_id, "months_deferred": request["months_requested"]},
            version=loan["version"] + 1,
        )
        return "approved"


class TokenFactory:
    """An OIDC issuer in a dictionary: a key pair, its JWKS, and tokens signed with it."""

    def __init__(self, key_id: str = "key-1") -> None:
        self.key_id = key_id
        self.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.fetches: list[str] = []

    def jwks(self) -> dict[str, Any]:
        jwk = jwt.algorithms.RSAAlgorithm.to_jwk(self.private_key.public_key(), as_dict=True)
        return {"keys": [{**jwk, "kid": self.key_id, "alg": "RS256", "use": "sig"}]}

    def fetch(self, url: str) -> dict[str, Any]:
        self.fetches.append(url)
        if url == DISCOVERY_URL:
            return {"issuer": ISSUER, "jwks_uri": JWKS_URL}
        if url == JWKS_URL:
            return self.jwks()
        raise RuntimeError(f"unexpected fetch of {url}")

    def token(
        self, role: str = "borrower", borrower_id: str | None = "B-1001", subject: str = "user-1", **changes: Any
    ) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {
            "sub": subject,
            "iss": ISSUER,
            "aud": AUDIENCE,
            "iat": now,
            "exp": now + 300,
            "token_use": "id",
            "custom:role": role,
        }
        if borrower_id is not None:
            claims["custom:borrower_id"] = borrower_id
        claims.update(changes)
        claims = {name: value for name, value in claims.items() if value is not None}
        return jwt.encode(claims, self.private_key, algorithm="RS256", headers={"kid": self.key_id})


class InMemoryEvents:
    def __init__(self) -> None:
        self.turns: dict[tuple[str, str], list[Turn]] = {}

    def append(self, actor_id: str, session_id: str, turns: list[Turn]) -> None:
        self.turns.setdefault((actor_id, session_id), []).extend(turns)

    def recent(self, actor_id: str, session_id: str, limit: int) -> list[Turn]:
        return self.turns.get((actor_id, session_id), [])[-limit:]


class InMemoryRecords:
    def __init__(self) -> None:
        self.values: dict[str, dict[str, str]] = {}

    def put(self, actor_id: str, key: str, value: str) -> None:
        check_preference(key, value)
        self.values.setdefault(actor_id, {})[key] = value

    def all(self, actor_id: str) -> dict[str, str]:
        return dict(self.values.get(actor_id, {}))


class ListAuditLog:
    def __init__(self) -> None:
        self.entries: list[dict[str, Any]] = []

    def record(self, entry: dict[str, Any]) -> None:
        self.entries.append(entry)
