from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from servicing.guardrails import GuardrailDefinition, load_definition
from servicing.policy import PolicyEngine, load_policies
from servicing.toolspec import ToolDef, load_toolspecs
from tests.unit.fakes import InMemoryStore, TokenFactory

ROOT = Path(__file__).resolve().parents[2]
GATEWAY_ARN = "arn:aws:bedrock-agentcore:us-east-1:111122223333:gateway/unit-test"
TODAY = date(2026, 12, 1)


@pytest.fixture(scope="session")
def root() -> Path:
    return ROOT


@pytest.fixture(scope="session")
def tools() -> list[ToolDef]:
    return load_toolspecs(ROOT / "toolspec")


@pytest.fixture(scope="session")
def engine(tools: list[ToolDef]) -> PolicyEngine:
    return PolicyEngine(load_policies(ROOT / "policy", GATEWAY_ARN), tools, GATEWAY_ARN)


@pytest.fixture(scope="session")
def definition() -> GuardrailDefinition:
    return load_definition(ROOT / "guardrail" / "guardrail.json")


@pytest.fixture(scope="session")
def issuer() -> TokenFactory:
    return TokenFactory()


def loan(borrower_id: str, loan_id: str, **changes: object) -> dict[str, object]:
    base: dict[str, object] = {
        "borrower_id": borrower_id,
        "loan_id": loan_id,
        "product": "personal_loan",
        "status": "current",
        "principal_cents": 1_000_000,
        "apr_bps": 1200,
        "monthly_payment_cents": 30_000,
        "fees_cents": 0,
        "interest_paid_through": "2026-11-21",
        "next_due_date": "2026-12-15",
        "servicing_note": "",
        "version": 1,
    }
    base.update(changes)
    return base


@pytest.fixture
def store() -> InMemoryStore:
    return InMemoryStore(
        loans=[
            loan("B-1001", "L-1001"),
            loan("B-1001", "L-1002", status="paid_off", principal_cents=0),
            loan("B-2002", "L-2001", principal_cents=2_200_000),
        ],
        payments=[
            {
                "borrower_id": "B-1001",
                "payment_id": f"L-1001#posted#2026-{month:02d}-15",
                "loan_id": "L-1001",
                "amount_cents": 30_000,
                "payment_date": f"2026-{month:02d}-15",
                "status": "posted",
            }
            for month in range(4, 12)
        ],
    )
