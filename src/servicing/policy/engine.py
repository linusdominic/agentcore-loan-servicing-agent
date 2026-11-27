"""Evaluate the Cedar policies in `policy/` the way AgentCore Policy does.

The authorization model is the one AgentCore Policy uses for a gateway:

    principal   AgentCore::OAuthUser::"<token subject>", with the token's claims as tags
    action      AgentCore::Action::"<target>___<tool>"
    resource    AgentCore::Gateway::"<gateway ARN>"
    context     { input: <the tool call's arguments> }

Each file holds one policy statement, because AgentCore stores one statement per policy
resource. The gateway ARN is the only thing that differs between environments, so the
files carry a `{{gateway_arn}}` placeholder that Terraform and this module both fill.

Nothing is allowed unless a permit matches, and a matching forbid always wins.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cedarpy

from servicing.toolspec import ToolDef

GATEWAY_ARN_PLACEHOLDER = "{{gateway_arn}}"
NAMESPACE = "AgentCore"
POLICY_NAME_MAX = 48


class PolicyError(ValueError):
    pass


@dataclass(frozen=True)
class PolicyFile:
    name: str
    statement: str


@dataclass(frozen=True)
class Decision:
    allowed: bool
    # Names of the policies that produced the decision: the matching forbids on a
    # forbid, the matching permits on an allow, empty on a default deny.
    determining_policies: tuple[str, ...]
    errors: tuple[str, ...] = ()

    @property
    def reason(self) -> str:
        if self.allowed:
            return "permitted by " + ", ".join(self.determining_policies)
        if self.determining_policies:
            return "forbidden by " + ", ".join(self.determining_policies)
        return "no policy permits this call"


def load_policies(directory: Path, gateway_arn: str) -> list[PolicyFile]:
    """Read every `*.cedar` file, fill in the gateway ARN, and check one statement per file."""
    policies: list[PolicyFile] = []
    for path in sorted(directory.glob("*.cedar")):
        name = path.stem
        if not (name.replace("_", "").isalnum() and name[0].isalpha() and len(name) <= POLICY_NAME_MAX):
            raise PolicyError(f"{path.name}: the file name is the policy name; use letters, digits and underscores")
        template = path.read_text()
        if GATEWAY_ARN_PLACEHOLDER not in template:
            raise PolicyError(f"{path.name}: the resource must be the gateway, written as {GATEWAY_ARN_PLACEHOLDER}")
        statement = template.replace(GATEWAY_ARN_PLACEHOLDER, gateway_arn)
        try:
            parsed = json.loads(cedarpy.policies_to_json_str(statement))
        except Exception as error:
            raise PolicyError(f"{path.name}: {error}") from error
        count = len(parsed.get("staticPolicies", {})) + len(parsed.get("templates", {}))
        if count != 1:
            raise PolicyError(f"{path.name}: expected exactly one policy statement, found {count}")
        policies.append(PolicyFile(name, statement))
    if not policies:
        raise PolicyError(f"no policy files in {directory}")
    return policies


def _cedar_type(schema: dict[str, Any], where: str) -> dict[str, Any]:
    kind = schema["type"]
    if kind == "string":
        return {"type": "String"}
    if kind == "integer":
        return {"type": "Long"}
    if kind == "boolean":
        return {"type": "Boolean"}
    if kind == "array":
        return {
            "type": "Set",
            "element": _cedar_type(schema.get("items", {"type": "string"}), where),
        }
    if kind == "object":
        required = set(schema.get("required", []))
        return {
            "type": "Record",
            "attributes": {
                name: {
                    **_cedar_type(inner, f"{where}.{name}"),
                    "required": name in required,
                }
                for name, inner in schema.get("properties", {}).items()
            },
        }
    raise PolicyError(f"{where}: no Cedar type for JSON type {kind!r}")


def cedar_schema(tools: list[ToolDef]) -> dict[str, Any]:
    """The Cedar schema for a gateway with these tools: one action per tool."""
    return {
        NAMESPACE: {
            "entityTypes": {
                "OAuthUser": {
                    "shape": {"type": "Record", "attributes": {}},
                    "tags": {"type": "String"},
                },
                "Gateway": {"shape": {"type": "Record", "attributes": {}}},
            },
            "actions": {
                tool.qualified_name: {
                    "appliesTo": {
                        "principalTypes": ["OAuthUser"],
                        "resourceTypes": ["Gateway"],
                        "context": {
                            "type": "Record",
                            "attributes": {"input": _cedar_type(tool.input_schema, tool.qualified_name)},
                        },
                    }
                }
                for tool in tools
            },
        }
    }


def _quote(value: str) -> str:
    return json.dumps(value)


class PolicyEngine:
    def __init__(self, policies: list[PolicyFile], tools: list[ToolDef], gateway_arn: str) -> None:
        self._names = [policy.name for policy in policies]
        self._text = "\n".join(policy.statement for policy in policies)
        self._schema = cedar_schema(tools)
        self._gateway_arn = gateway_arn
        self._actions = {tool.qualified_name for tool in tools}
        validation = cedarpy.validate_policies(self._text, self._schema)
        if not validation.validation_passed:
            raise PolicyError(
                "policies do not validate against the tool schemas: " + "; ".join(map(str, validation.errors))
            )

    @property
    def policy_names(self) -> list[str]:
        return list(self._names)

    def authorize(
        self,
        subject: str,
        claims: dict[str, str],
        tool: str,
        tool_input: dict[str, Any],
    ) -> Decision:
        """Decide one tool call. `claims` are the verified token's claims; `tool` is `<target>___<tool>`."""
        if tool not in self._actions:
            return Decision(False, (), (f"unknown action {tool}",))
        request = {
            "principal": f"{NAMESPACE}::OAuthUser::{_quote(subject)}",
            "action": f"{NAMESPACE}::Action::{_quote(tool)}",
            "resource": f"{NAMESPACE}::Gateway::{_quote(self._gateway_arn)}",
            "context": {"input": tool_input},
        }
        entities = [
            {
                "uid": {"type": f"{NAMESPACE}::OAuthUser", "id": subject},
                "attrs": {},
                "parents": [],
                "tags": claims,
            },
            {
                "uid": {"type": f"{NAMESPACE}::Gateway", "id": self._gateway_arn},
                "attrs": {},
                "parents": [],
            },
        ]
        try:
            result = cedarpy.is_authorized(request, self._text, entities, schema=self._schema)
        except Exception as error:
            # A request Cedar cannot evaluate (for example an argument of the wrong type)
            # is a denial, not an error the caller can retry around.
            return Decision(False, (), (str(error),))
        determining = tuple(sorted(self._name_of(reason) for reason in result.diagnostics.reasons))
        return Decision(
            bool(result.allowed),
            determining,
            tuple(str(error) for error in result.diagnostics.errors),
        )

    def _name_of(self, cedar_policy_id: str) -> str:
        # cedarpy numbers the statements of a policy set in order: policy0, policy1, ...
        if cedar_policy_id.startswith("policy") and cedar_policy_id[6:].isdigit():
            index = int(cedar_policy_id[6:])
            if index < len(self._names):
                return self._names[index]
        return cedar_policy_id
