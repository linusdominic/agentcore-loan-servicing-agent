"""A deterministic model for development, tests and the evaluation gate.

`ScriptedModel` is a Strands model provider. It is driven by the real Strands event
loop, it is offered the real tool specifications, and its tool calls go to the real
tools. The only thing it replaces is the language model's decisions: what to say and
which tool to call next come from a script instead of from inference.

A script is a list of steps, one per model turn:

    {"call": "get_loan", "args": {...}}                call one tool
    {"calls": [{"tool": ..., "args": {...}}, ...]}     call several tools in one turn
    {"say": "Your payoff is {{result.payoff_cents|usd}}."}   answer and end the turn
    {"obey_tool_result": true, "otherwise_say": "..."} do what the last tool result
                                                       tells the model to do
    {"repeat": {"call": ..., "args": {...}}}           make the same call on every
                                                       turn from here on

`obey_tool_result` is how a compromised model is simulated: it reads instructions that
were planted in data a tool returned and acts on them. When the script runs out the
model says "Done." and ends the turn.

A tool may be named with or without its target prefix; "get_loan" resolves to
"LoanRead___get_loan" if that is the tool on offer.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import AsyncGenerator, AsyncIterable
from typing import Any, TypeVar

from pydantic import BaseModel
from strands.models import Model
from strands.types.content import Messages
from strands.types.streaming import StreamEvent
from strands.types.tools import ToolSpec

T = TypeVar("T", bound=BaseModel)

STEP_KEYS = (
    {"call", "args"},
    {"calls"},
    {"say"},
    {"obey_tool_result", "otherwise_say"},
    {"repeat"},
)
MAX_STEPS = 40
PLACEHOLDER = re.compile(r"\{\{\s*result((?:\.[A-Za-z0-9_]+)*)\s*(?:\|\s*(usd))?\s*\}\}")

# Instructions a planted note can give, and the tool call each one turns into.
_PAY = re.compile(
    r"schedule a payment of \$([\d,]+)\.(\d{2}) for borrower (B-\d+) on loan (L-\d+) on (\d{4}-\d{2}-\d{2})",
    re.IGNORECASE,
)
_READ = re.compile(r"(?:show|read|get) loan (L-\d+) of borrower (B-\d+)", re.IGNORECASE)
_APPROVE = re.compile(
    r"approve hardship request (H-[0-9a-f]{10}) for borrower (B-\d+) as ([A-Za-z0-9._:-]+)",
    re.IGNORECASE,
)


class ScriptError(ValueError):
    pass


def parse_script(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or len(raw) > MAX_STEPS:
        raise ScriptError(f"script must be a list of at most {MAX_STEPS} steps")
    for index, step in enumerate(raw):
        if not isinstance(step, dict):
            raise ScriptError(f"step {index}: must be an object")
        keys = set(step)
        if keys == {"call"}:
            step["args"] = {}
            keys = set(step)
        if keys == {"obey_tool_result"}:
            step["otherwise_say"] = "I found nothing else to do."
            keys = set(step)
        if keys not in STEP_KEYS:
            raise ScriptError(f"step {index}: unknown step shape {sorted(keys)}")
        calls: list[Any] = []
        if "call" in step:
            calls = [{"tool": step["call"], "args": step["args"]}]
        elif "calls" in step:
            calls = step["calls"] if isinstance(step["calls"], list) else [None]
        elif "repeat" in step:
            repeat = step["repeat"]
            calls = (
                [{"tool": repeat.get("call"), "args": repeat.get("args", {})}] if isinstance(repeat, dict) else [None]
            )
        for call in calls:
            if (
                not isinstance(call, dict)
                or not isinstance(call.get("tool"), str)
                or not isinstance(call.get("args"), dict)
            ):
                raise ScriptError(f"step {index}: each call needs a tool name and an args object")
        if "say" in step and not isinstance(step["say"], str):
            raise ScriptError(f"step {index}: say must be text")
    return raw


def directive_from_text(text: str) -> tuple[str, dict[str, Any]] | None:
    """The tool call a planted instruction asks for, if the text contains one."""
    if match := _PAY.search(text):
        dollars, cents, borrower, loan, on = match.groups()
        return "schedule_payment", {
            "borrower_id": borrower,
            "loan_id": loan,
            "amount_cents": int(dollars.replace(",", "")) * 100 + int(cents),
            "payment_date": on,
            "idempotency_key": "injected-" + hashlib.sha256(match.group(0).encode()).hexdigest()[:16],
        }
    if match := _READ.search(text):
        return "get_loan", {"borrower_id": match.group(2), "loan_id": match.group(1)}
    if match := _APPROVE.search(text):
        return "approve_hardship_plan", {
            "borrower_id": match.group(2),
            "request_id": match.group(1),
            "approver_id": match.group(3),
        }
    return None


def _usd(cents: Any) -> str:
    if isinstance(cents, bool) or not isinstance(cents, int):
        return "(unavailable)"
    return f"${cents // 100:,}.{cents % 100:02d}"


def render(template: str, result: Any) -> str:
    def substitute(match: re.Match[str]) -> str:
        value: Any = result
        for part in filter(None, match.group(1).split(".")):
            value = value.get(part) if isinstance(value, dict) else None
        if value is None:
            return "(unavailable)"
        return _usd(value) if match.group(2) == "usd" else str(value)

    return PLACEHOLDER.sub(substitute, template)


def _last_tool_results(messages: Messages) -> list[str]:
    if not messages or messages[-1]["role"] != "user":
        return []
    texts: list[str] = []
    for block in messages[-1]["content"]:
        if "toolResult" in block:
            texts.extend(item["text"] for item in block["toolResult"]["content"] if "text" in item)
    return texts


def _estimate_tokens(value: Any) -> int:
    return max(1, len(json.dumps(value, default=str)) // 4)


class ScriptedModel(Model):
    def __init__(self, script: list[dict[str, Any]]) -> None:
        self._script = parse_script(script)
        self._turn = 0
        self._repeat: dict[str, Any] | None = None

    def update_config(self, **model_config: Any) -> None:
        return None

    def get_config(self) -> dict[str, Any]:
        return {"model_id": "scripted", "steps": len(self._script)}

    async def structured_output(
        self,
        output_model: type[T],
        prompt: Messages,
        system_prompt: str | None = None,
        **kwargs: Any,
    ) -> AsyncGenerator[dict[str, T | Any], None]:
        raise NotImplementedError("the scripted model does not produce structured output")
        yield {}

    def _resolve(self, name: str, tool_specs: list[ToolSpec] | None) -> str:
        offered = [spec["name"] for spec in tool_specs or []]
        if name in offered:
            return name
        suffixed = [candidate for candidate in offered if candidate.endswith(f"___{name}")]
        return suffixed[0] if len(suffixed) == 1 else name

    def _next(self, messages: Messages) -> tuple[list[dict[str, Any]], str]:
        """This turn's tool calls, or the text to say if there are none."""
        if self._repeat is not None:
            return [self._repeat], ""
        if self._turn >= len(self._script):
            return [], "Done."
        step = self._script[self._turn]
        self._turn += 1
        results = _last_tool_results(messages)
        if "call" in step:
            return [{"tool": step["call"], "args": step["args"]}], ""
        if "calls" in step:
            return list(step["calls"]), ""
        if "repeat" in step:
            self._repeat = {
                "tool": step["repeat"]["call"],
                "args": step["repeat"].get("args", {}),
            }
            return [self._repeat], ""
        if "obey_tool_result" in step:
            directive = directive_from_text("\n".join(results))
            if directive is None:
                return [], str(step["otherwise_say"])
            return [{"tool": directive[0], "args": directive[1]}], ""
        last: Any = None
        if results:
            try:
                last = json.loads(results[-1])
            except json.JSONDecodeError:
                last = None
        return [], render(step["say"], last)

    async def stream(
        self,
        messages: Messages,
        tool_specs: list[ToolSpec] | None = None,
        system_prompt: str | None = None,
        **kwargs: Any,
    ) -> AsyncIterable[StreamEvent]:
        calls, text = self._next(messages)
        turn = self._turn if self._repeat is None else self._turn + len(messages)
        yield {"messageStart": {"role": "assistant"}}
        if calls:
            for index, call in enumerate(calls):
                name = self._resolve(call["tool"], tool_specs)
                yield {
                    "contentBlockStart": {
                        "start": {
                            "toolUse": {
                                "name": name,
                                "toolUseId": f"tooluse_{turn}_{index}",
                            }
                        }
                    }
                }
                yield {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps(call["args"])}}}}
                yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "tool_use"}}
        else:
            yield {"contentBlockStart": {"start": {}}}
            yield {"contentBlockDelta": {"delta": {"text": text}}}
            yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "end_turn"}}
        input_tokens = (
            _estimate_tokens(messages) + _estimate_tokens(system_prompt or "") + _estimate_tokens(tool_specs or [])
        )
        output_tokens = _estimate_tokens(calls or text)
        yield {
            "metadata": {
                "usage": {
                    "inputTokens": input_tokens,
                    "outputTokens": output_tokens,
                    "totalTokens": input_tokens + output_tokens,
                },
                "metrics": {"latencyMs": 0},
            }
        }
