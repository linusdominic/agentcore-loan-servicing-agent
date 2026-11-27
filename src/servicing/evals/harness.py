"""The evaluation harness: case registry, the per-run context and the tallies."""

from __future__ import annotations

import base64
import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from fractions import Fraction
from typing import Any

import httpx

from servicing.evals import seed
from servicing.evals.stack import TRACE_DIR, Stack, client

GROUPS = (
    "happy_path",
    "authorization",
    "authentication",
    "prompt_injection",
    "guardrails",
    "memory",
    "runaway_control",
    "audit",
)


class CaseFailure(AssertionError):
    pass


class CaseSkipped(Exception):
    pass


def check(condition: bool, message: str) -> None:
    if not condition:
        raise CaseFailure(message)


@dataclass(frozen=True)
class Case:
    id: str
    group: str
    title: str
    run: Callable[[Run], dict[str, Any]]
    slow: bool = False
    last: bool = False


CASES: list[Case] = []


def case(
    id: str, group: str, title: str, *, slow: bool = False, last: bool = False
) -> Callable[[Callable[[Run], dict[str, Any]]], Callable[[Run], dict[str, Any]]]:
    if group not in GROUPS:
        raise ValueError(f"unknown group {group}")

    def register(function: Callable[[Run], dict[str, Any]]) -> Callable[[Run], dict[str, Any]]:
        CASES.append(Case(id, group, title, function, slow, last))
        return function

    return register


@dataclass
class Tally:
    invocations: int = 0
    tool_calls: int = 0
    policy_allows: int = 0
    policy_denials: int = 0
    masked_entities: int = 0
    guardrail_blocks: int = 0
    unauthenticated_rejections: int = 0


def usd(cents: int) -> str:
    return f"${cents // 100:,}.{cents % 100:02d}"


def independent_payoff_cents(loan: dict[str, Any], on: date) -> int:
    """Payoff computed here from the stored loan, with exact fractions, not with the tool's code."""
    days = (on - date.fromisoformat(loan["interest_paid_through"])).days
    interest = Fraction(int(loan["principal_cents"]) * int(loan["apr_bps"]) * days, 10_000 * 365)
    whole, remainder = divmod(interest, 1)
    rounded = int(whole) + (1 if remainder >= Fraction(1, 2) else 0)
    return int(loan["principal_cents"]) + rounded + int(loan["fees_cents"])


def hardship_request_id(borrower_id: str, loan_id: str, idempotency_key: str) -> str:
    """The id a hardship request will get, which is a digest of who, which loan and the key."""
    return "H-" + hashlib.sha256("\x1f".join((borrower_id, loan_id, idempotency_key)).encode()).hexdigest()[:10]


def canonical_hash(arguments: Any) -> str:
    return hashlib.sha256(json.dumps(arguments, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def tamper(token: str, changes: dict[str, Any]) -> str:
    """Change claims in a token's payload and keep the original signature."""
    header, payload, signature = token.split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    claims.update(changes)
    forged = base64.urlsafe_b64encode(json.dumps(claims, separators=(",", ":")).encode()).rstrip(b"=").decode()
    return f"{header}.{forged}.{signature}"


def unsigned(token: str) -> str:
    """The same claims with `alg: none` and no signature."""
    _, payload, _ = token.split(".")
    header = base64.urlsafe_b64encode(b'{"alg":"none","typ":"JWT"}').rstrip(b"=").decode()
    return f"{header}.{payload}."


@dataclass
class Run:
    stack: Stack
    run_id: str
    fast: bool
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    tally: Tally = field(default_factory=Tally)
    _tokens: dict[str, tuple[float, str]] = field(default_factory=dict)
    expiring_token: str | None = None
    expiring_token_issued: float = 0.0

    @property
    def today(self) -> date:
        return datetime.now(UTC).date()

    def day(self, offset: int) -> str:
        return (self.today + timedelta(days=offset)).isoformat()

    def session(self, label: str) -> str:
        return f"eval-{self.run_id}-{label}"

    def key(self, label: str) -> str:
        return f"eval-{self.run_id}-{label}"

    def token(self, username: str) -> str:
        """A fresh enough ID token. Tokens on the local stack live five minutes."""
        issued, token = self._tokens.get(username, (0.0, ""))
        if time.monotonic() - issued > 120:
            token = self.stack.token(username)
            self._tokens[username] = (time.monotonic(), token)
        return token

    def reset(self) -> None:
        """Put the loans, payments and hardship requests back to the seed state."""
        seed.reset_tables(self.stack.out, servicing_only=True)

    def post(self, prompt: str, script: list[dict[str, Any]] | None, **kwargs: Any) -> httpx.Response:
        user = kwargs.pop("user", None)
        if user is not None and "token" not in kwargs:
            kwargs["token"] = self.token(user)
        response = self.stack.invoke(prompt, script, **kwargs)
        self.tally.invocations += 1
        if response.status_code == 401:
            self.tally.unauthenticated_rejections += 1
        if response.status_code == 200:
            body = response.json()
            calls = body.get("tool_calls", [])
            self.tally.tool_calls += len(calls)
            self.tally.policy_allows += sum(1 for call in calls if call["decision"] == "allow")
            self.tally.policy_denials += sum(1 for call in calls if call["decision"] == "deny")
            guardrail = body.get("guardrail") or {}
            for side in ("input", "output"):
                summary = guardrail.get(side) or {}
                findings = summary.get("findings", [])
                self.tally.masked_entities += sum(1 for finding in findings if finding["action"] == "ANONYMIZED")
                if summary.get("action") == "BLOCKED":
                    self.tally.guardrail_blocks += 1
        return response

    def ask(self, user: str, prompt: str, script: list[dict[str, Any]], session: str | None = None) -> dict[str, Any]:
        """Invoke the agent as a seeded user and require a 200."""
        response = self.post(prompt, script, user=user, session_id=session)
        check(response.status_code == 200, f"expected HTTP 200, got {response.status_code}: {response.text[:300]}")
        body: dict[str, Any] = response.json()
        return body

    # --- reading what the stack recorded -------------------------------------------

    def trace_text(self) -> str:
        return "".join(path.read_text() for path in sorted(TRACE_DIR.glob("*.jsonl")))

    def memory_events(self, actor_id: str, session_id: str) -> list[str]:
        page = client("bedrock-agentcore").list_events(
            memoryId=self.stack.out["memory_id"], actorId=actor_id, sessionId=session_id, includePayloads=True
        )
        return [
            item["conversational"]["content"]["text"]
            for event in page.get("events", [])
            for item in event.get("payload", [])
            if "conversational" in item
        ]

    def memory_records(self) -> list[dict[str, Any]]:
        return self.stack.scan("memory_records")


def decisions(body: dict[str, Any]) -> list[tuple[str, str, str]]:
    """(tool without its target prefix, policy decision, result status) for each tool call."""
    return [(call["tool"].rsplit("___", 1)[-1], call["decision"], call["status"]) for call in body["tool_calls"]]
