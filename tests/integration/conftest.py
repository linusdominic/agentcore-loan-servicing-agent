from __future__ import annotations

import uuid

import pytest

from servicing.evals import seed
from servicing.evals.stack import Stack


@pytest.fixture(scope="session")
def stack() -> Stack:
    return Stack.connect()


@pytest.fixture
def clean(stack: Stack) -> Stack:
    """The stack with its loans, payments and hardship requests back at the seed state."""
    seed.reset_tables(stack.out, servicing_only=True)
    return stack


@pytest.fixture
def session_id() -> str:
    return f"e2e-{uuid.uuid4().hex}"
