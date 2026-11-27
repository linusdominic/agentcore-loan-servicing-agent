"""Access to the deployed local stack from the host.

Everything here goes to the emulator on loopback with the dummy credentials. The
endpoint is checked before any client is created, so these tools cannot be pointed at
an AWS account by mistake.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import string
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import boto3
import httpx

ROOT = Path(__file__).resolve().parents[3]
RUN_DIR = ROOT / ".run"
OUTPUTS_FILE = RUN_DIR / "outputs.json"
USERS_FILE = RUN_DIR / "test-users.json"
STACK_ENV_FILE = RUN_DIR / "stack.env"
TRACE_DIR = RUN_DIR / "traces"
LOOPBACK = re.compile(r"^http://(localhost|127\.0\.0\.1):\d{2,5}$")
SESSION_HEADER = "X-Amzn-Bedrock-AgentCore-Runtime-Session-Id"


class StackError(RuntimeError):
    pass


def emulator_endpoint() -> str:
    endpoint = os.environ.get("AWS_ENDPOINT_URL", "")
    if not LOOPBACK.fullmatch(endpoint):
        raise StackError(f"AWS_ENDPOINT_URL must be the emulator on loopback, got {endpoint!r}. Run through make.")
    if os.environ.get("AWS_ACCESS_KEY_ID") != "test" or os.environ.get("AWS_SECRET_ACCESS_KEY") != "test":
        raise StackError("the stack tools only run with the dummy credentials test/test. Run through make.")
    return endpoint


def client(service: str) -> Any:
    return boto3.client(service, endpoint_url=emulator_endpoint(), region_name="us-east-1")


def resource(service: str) -> Any:
    return boto3.resource(service, endpoint_url=emulator_endpoint(), region_name="us-east-1")


def outputs() -> dict[str, Any]:
    if not OUTPUTS_FILE.exists():
        raise StackError("no .run/outputs.json. Run `make deploy` first.")
    return {name: entry["value"] for name, entry in json.loads(OUTPUTS_FILE.read_text()).items()}


def new_password() -> str:
    """A random test password that satisfies the pool's policy."""
    alphabet = string.ascii_letters + string.digits
    return "Aa1!" + "".join(secrets.choice(alphabet) for _ in range(20))


@dataclass
class Stack:
    """Handles on the running stack for the demo, the integration tests and the eval."""

    agent_url: str
    gateway_url: str
    out: dict[str, Any]
    users: dict[str, dict[str, str]]

    @classmethod
    def connect(cls) -> Stack:
        emulator_endpoint()
        if not USERS_FILE.exists():
            raise StackError("no .run/test-users.json. Run `make deploy` (it seeds the stack) first.")
        return cls(
            agent_url=f"http://localhost:{os.environ.get('AGENT_PORT', '45671')}",
            gateway_url=f"http://localhost:{os.environ.get('GATEWAY_PORT', '45672')}",
            out=outputs(),
            users=json.loads(USERS_FILE.read_text()),
        )

    # --- identity -------------------------------------------------------------------

    def tokens(self, username: str, client_id: str | None = None) -> dict[str, str]:
        """Sign a seeded test user in. Returns Cognito's IdToken and AccessToken."""
        user = self.users[username]
        result = client("cognito-idp").initiate_auth(
            ClientId=client_id or self.out["client_id"],
            AuthFlow="USER_PASSWORD_AUTH",
            AuthParameters={"USERNAME": username, "PASSWORD": user["password"]},
        )
        issued: dict[str, str] = result["AuthenticationResult"]
        return issued

    def token(self, username: str, client_id: str | None = None) -> str:
        """The ID token for a seeded test user, which is the token callers present."""
        return self.tokens(username, client_id)["IdToken"]

    def subject(self, username: str) -> str:
        return self.users[username]["sub"]

    # --- the agent ------------------------------------------------------------------

    def invoke(
        self,
        prompt: str,
        script: list[dict[str, Any]] | None = None,
        *,
        user: str | None = None,
        token: str | None = None,
        session_id: str | None = None,
        timeout: float = 60.0,
    ) -> httpx.Response:
        headers = {"Content-Type": "application/json"}
        bearer = token if token is not None else (self.token(user) if user else None)
        if bearer is not None:
            headers["Authorization"] = f"Bearer {bearer}"
        if session_id:
            headers[SESSION_HEADER] = session_id
        payload: dict[str, Any] = {"prompt": prompt}
        if script is not None:
            payload["script"] = script
        return httpx.post(f"{self.agent_url}/invocations", json=payload, headers=headers, timeout=timeout)

    # --- the database ---------------------------------------------------------------

    def table(self, role: str) -> Any:
        return resource("dynamodb").Table(self.out["table_names"][role])

    def scan(self, role: str) -> list[dict[str, Any]]:
        table, items, kwargs = self.table(role), [], {"ConsistentRead": True}
        while True:
            page = table.scan(**kwargs)
            items.extend(page.get("Items", []))
            if "LastEvaluatedKey" not in page:
                return items
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def loan(self, borrower_id: str, loan_id: str) -> dict[str, Any]:
        found = self.table("loans").get_item(Key={"borrower_id": borrower_id, "loan_id": loan_id}, ConsistentRead=True)
        item: dict[str, Any] = found["Item"]
        return item

    def payments(self, borrower_id: str, status: str | None = None) -> list[dict[str, Any]]:
        rows = [row for row in self.scan("payments") if row["borrower_id"] == borrower_id]
        return [row for row in rows if status is None or row["status"] == status]

    def hardship(self, borrower_id: str) -> list[dict[str, Any]]:
        return [row for row in self.scan("hardship") if row["borrower_id"] == borrower_id]

    def audit(self, session_id: str | None = None) -> list[dict[str, Any]]:
        rows = self.scan("audit")
        return [row for row in rows if session_id is None or row["session_id"] == session_id]
