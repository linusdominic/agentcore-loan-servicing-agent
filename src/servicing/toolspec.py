"""Tool schemas, read from `toolspec/<Target>.json`.

One file per gateway target. The file is the tool schema document AgentCore Gateway
takes for a Lambda target (a JSON array of name, description and inputSchema), so
Terraform uploads it unchanged and the local gateway serves it unchanged. The Cedar
schema that the policies are validated against is generated from the same files.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

TARGET_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,47}$")
TOOL_NAME = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
DELIMITER = "___"
# The subset of JSON Schema a gateway tool schema may use.
SCHEMA_KEYWORDS = frozenset({"type", "properties", "required", "items", "description"})
SCHEMA_TYPES = frozenset({"object", "string", "integer", "boolean", "array"})


class ToolSpecError(ValueError):
    pass


@dataclass(frozen=True)
class ToolDef:
    target: str
    name: str
    description: str
    input_schema: dict[str, Any]

    @property
    def qualified_name(self) -> str:
        """The name the agent sees and the policies refer to: `<target>___<tool>`."""
        return f"{self.target}{DELIMITER}{self.name}"


def _check_schema(schema: Any, where: str) -> None:
    if not isinstance(schema, dict):
        raise ToolSpecError(f"{where}: schema must be an object")
    unknown = set(schema) - SCHEMA_KEYWORDS
    if unknown:
        raise ToolSpecError(f"{where}: unsupported schema keywords {sorted(unknown)}")
    if schema.get("type") not in SCHEMA_TYPES:
        raise ToolSpecError(f"{where}: type must be one of {sorted(SCHEMA_TYPES)}")
    properties = schema.get("properties", {})
    for name, inner in properties.items():
        _check_schema(inner, f"{where}.{name}")
    missing = set(schema.get("required", [])) - set(properties)
    if missing:
        raise ToolSpecError(f"{where}: required names {sorted(missing)} are not properties")
    if "items" in schema:
        _check_schema(schema["items"], f"{where}[]")


def load_toolspecs(directory: Path) -> list[ToolDef]:
    tools: list[ToolDef] = []
    for path in sorted(directory.glob("*.json")):
        target = path.stem
        if not TARGET_NAME.fullmatch(target):
            raise ToolSpecError(f"{path.name}: target name must match {TARGET_NAME.pattern}")
        definitions = json.loads(path.read_text())
        if not isinstance(definitions, list) or not definitions:
            raise ToolSpecError(f"{path.name}: expected a non-empty JSON array of tool definitions")
        for definition in definitions:
            if set(definition) != {"name", "description", "inputSchema"}:
                raise ToolSpecError(f"{path.name}: each tool needs exactly name, description and inputSchema")
            name = definition["name"]
            if not isinstance(name, str) or not TOOL_NAME.fullmatch(name):
                raise ToolSpecError(f"{path.name}: tool name {name!r} must match {TOOL_NAME.pattern}")
            _check_schema(definition["inputSchema"], f"{target}.{name}")
            if definition["inputSchema"]["type"] != "object":
                raise ToolSpecError(f"{target}.{name}: inputSchema must be an object")
            tools.append(ToolDef(target, name, definition["description"], definition["inputSchema"]))
    names = [tool.name for tool in tools]
    duplicates = {name for name in names if names.count(name) > 1}
    if duplicates:
        raise ToolSpecError(f"tool names must be unique across targets: {sorted(duplicates)}")
    if not tools:
        raise ToolSpecError(f"no tool schema files in {directory}")
    return tools
