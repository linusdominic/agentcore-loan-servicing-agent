"""Lambda entry points for the two gateway targets.

AgentCore Gateway invokes a Lambda target with the tool's arguments as the event and
the tool name in `context.client_context.custom["bedrockAgentCoreToolName"]`, written
as `<target>___<tool>`. The local gateway invokes the same functions the same way.

There are two functions so that there can be two IAM roles: the read function's role
cannot write to any table. Each entry point also refuses the other one's tools.
"""

from __future__ import annotations

import inspect
import json
import os
import time
from typing import Any

from servicing.tools.errors import ToolError
from servicing.tools.service import LoanService

READ_TOOLS = frozenset({"list_loans", "get_loan", "get_payment_history", "quote_payoff"})
WRITE_TOOLS = frozenset({"schedule_payment", "request_hardship_plan", "approve_hardship_plan"})
TOOL_NAME_KEY = "bedrockAgentCoreToolName"
TOOL_NAME_DELIMITER = "___"

_service: LoanService | None = None


def _get_service() -> LoanService:
    global _service
    if _service is None:
        import boto3

        from servicing.tools.store import DynamoStore

        _service = LoanService(
            DynamoStore(
                boto3.resource("dynamodb"),
                loans_table=os.environ["LOANS_TABLE"],
                payments_table=os.environ["PAYMENTS_TABLE"],
                hardship_table=os.environ["HARDSHIP_TABLE"],
            )
        )
    return _service


def tool_name_from_context(context: Any) -> str:
    custom = getattr(getattr(context, "client_context", None), "custom", None) or {}
    qualified = custom.get(TOOL_NAME_KEY)
    if not isinstance(qualified, str) or not qualified:
        raise ToolError("invalid_request", "The invocation did not name a tool.")
    return qualified.rsplit(TOOL_NAME_DELIMITER, 1)[-1]


def dispatch(service: LoanService, tool: str, arguments: Any, allowed: frozenset[str]) -> dict[str, Any]:
    """Run one tool. Always returns a JSON-serialisable dict, never raises for bad input."""
    try:
        if tool not in allowed:
            raise ToolError("unknown_tool", f"This target does not provide a tool named {tool}.")
        if not isinstance(arguments, dict):
            raise ToolError("invalid_arguments", "Tool arguments must be a JSON object.")
        method = getattr(service, tool)
        try:
            inspect.signature(method).bind(**arguments)
        except TypeError:
            raise ToolError("invalid_arguments", f"The arguments do not match what {tool} accepts.") from None
        result: dict[str, Any] = method(**arguments)
        return result
    except ToolError as refused:
        return refused.as_result()


def _handle(event: Any, context: Any, allowed: frozenset[str]) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        tool = tool_name_from_context(context)
    except ToolError as refused:
        return refused.as_result()
    result = dispatch(_get_service(), tool, event, allowed)
    error = result.get("error")
    # One line per call. Identifiers and outcome only: no amounts, no free text.
    print(
        json.dumps(
            {
                "tool": tool,
                "borrower_id": event.get("borrower_id") if isinstance(event, dict) else None,
                "outcome": error["code"] if isinstance(error, dict) else "ok",
                "ms": round((time.perf_counter() - started) * 1000, 1),
                "request_id": getattr(context, "aws_request_id", None),
            }
        )
    )
    return result


def read_handler(event: Any, context: Any) -> dict[str, Any]:
    return _handle(event, context, READ_TOOLS)


def write_handler(event: Any, context: Any) -> dict[str, Any]:
    return _handle(event, context, WRITE_TOOLS)
