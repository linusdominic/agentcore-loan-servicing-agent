"""The single-source property: one copy of each rule, read by both environments.

The Cedar policies, the tool schemas, the guardrail definition and the Lambda handlers
exist once. Terraform (for AWS) and the local gateway, guardrail and functions all read
those same files. These tests fail if a second copy appears or the copies drift.
"""

from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

import boto3

from servicing.guardrails.definition import SUPPORTED_PII_TYPES, GuardrailDefinition
from servicing.guardrails.local import BUILT_IN
from servicing.policy import GATEWAY_ARN_PLACEHOLDER, load_policies
from servicing.tools import handler
from servicing.toolspec import ToolDef
from tests.unit.conftest import GATEWAY_ARN


def read(path: Path) -> str:
    return path.read_text()


def assigns(text: str, name: str, value: str) -> bool:
    """Whether Terraform source sets `name = value`, whatever the alignment."""
    return re.search(rf"^\s*{re.escape(name)}\s*=\s*{re.escape(value)}\s*$", text, flags=re.MULTILINE) is not None


def test_terraform_builds_the_agentcore_policies_from_the_policy_directory(root: Path) -> None:
    module = read(root / "infra/modules/agentcore/policy.tf")
    assert 'fileset(var.policy_dir, "*.cedar")' in module
    assert GATEWAY_ARN_PLACEHOLDER in module, "Terraform fills the same placeholder the gateway fills"
    assert assigns(read(root / "infra/envs/aws/main.tf"), "policy_dir", '"${path.root}/../../../policy"')
    # No Cedar is written inline anywhere in the Terraform.
    for path in (root / "infra").rglob("*.tf"):
        assert not re.search(r"^\s*(permit|forbid)\s*\(", read(path), flags=re.MULTILINE), path


def test_the_local_gateway_reads_the_same_policy_directory(root: Path) -> None:
    dockerfile = read(root / "Dockerfile")
    assert "COPY policy ./policy" in dockerfile and "POLICY_DIR=/app/policy" in dockerfile
    assert "load_policies(settings.policy_dir" in read(root / "src/servicing/gateway/app.py")
    # There is one directory of Cedar files in the repository.
    everywhere = sorted(path for path in root.rglob("*.cedar") if ".venv" not in path.parts)
    assert everywhere == sorted((root / "policy").glob("*.cedar"))


def test_every_tool_is_named_by_a_permit_and_every_policy_action_is_a_tool(root: Path, tools: list[ToolDef]) -> None:
    policies = load_policies(root / "policy", GATEWAY_ARN)
    permits = "\n".join(
        policy.statement for policy in policies if re.search(r"^permit", policy.statement, re.MULTILINE)
    )
    everything = "\n".join(policy.statement for policy in policies)
    for tool in tools:
        assert f'AgentCore::Action::"{tool.qualified_name}"' in permits, f"no permit mentions {tool.qualified_name}"
    named = set(re.findall(r'AgentCore::Action::"([^"]+)"', everything))
    assert named == {tool.qualified_name for tool in tools}


def test_terraform_serves_the_tool_schema_files_unchanged(root: Path, tools: list[ToolDef]) -> None:
    module = read(root / "infra/modules/agentcore/gateway.tf")
    assert assigns(module, "source", '"${var.toolspec_dir}/${each.key}.json"')
    assert assigns(read(root / "infra/envs/aws/main.tf"), "toolspec_dir", '"${path.root}/../../../toolspec"')
    targets = sorted({tool.target for tool in tools})
    assert targets == sorted(path.stem for path in (root / "toolspec").glob("*.json"))
    # The targets Terraform creates in AWS and the ones the local gateway is given.
    for target in targets:
        assert re.search(rf"\b{target}\s*=", read(root / "infra/envs/aws/main.tf")), target
        assert f'"{target}"' in read(root / "src/servicing/evals/seed.py"), target


def test_each_lambda_entry_point_serves_exactly_its_targets_tools(tools: list[ToolDef]) -> None:
    by_target = {target: {tool.name for tool in tools if tool.target == target} for target in ("LoanRead", "LoanWrite")}
    assert by_target["LoanRead"] == set(handler.READ_TOOLS)
    assert by_target["LoanWrite"] == set(handler.WRITE_TOOLS)


def test_both_environments_deploy_the_same_lambda_package_and_handlers(root: Path) -> None:
    for env in ("local", "aws"):
        assert assigns(read(root / f"infra/envs/{env}/main.tf"), "package_path", '"${var.build_dir}/tools.zip"')
    module = read(root / "infra/modules/tools/main.tf")
    assert "servicing.tools.handler.read_handler" in module and "servicing.tools.handler.write_handler" in module


def test_the_lambda_package_needs_nothing_but_the_standard_library_and_boto3(root: Path) -> None:
    allowed = set(sys.stdlib_module_names) | {"boto3", "botocore", "servicing"}
    for path in (root / "src/servicing/tools").glob("*.py"):
        for node in ast.walk(ast.parse(read(path))):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                assert name.split(".")[0] in allowed, f"{path.name} imports {name}"
                if name.startswith("servicing"):
                    assert name.startswith("servicing.tools"), f"{path.name} imports {name} from outside the package"


def test_terraform_builds_the_bedrock_guardrail_from_the_definition_file(root: Path) -> None:
    module = read(root / "infra/modules/guardrail/main.tf")
    assert "jsondecode(file(var.definition_path))" in module
    for key in (
        "pii_entities",
        "regexes",
        "denied_topics",
        "blocked_words",
        "blocked_input_message",
        "blocked_output_message",
    ):
        assert f"local.definition.{key}" in module, f"Terraform does not use {key}"
    aws_root = read(root / "infra/envs/aws/main.tf")
    assert assigns(aws_root, "definition_path", '"${path.root}/../../../guardrail/guardrail.json"')
    assert "COPY guardrail ./guardrail" in read(root / "Dockerfile")


def test_every_guardrail_entity_is_one_bedrock_knows_and_the_local_engine_detects(
    root: Path, definition: GuardrailDefinition
) -> None:
    model = boto3.client(
        "bedrock", region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="x"
    ).meta.service_model
    bedrock_types = set(model.shape_for("GuardrailPiiEntityType").enum)
    for entity in definition.pii_entities:
        assert entity.type in bedrock_types, f"{entity.type} is not a Bedrock PII entity type"
        assert entity.type in BUILT_IN, f"{entity.type} has no local detector"
    assert set(BUILT_IN) == SUPPORTED_PII_TYPES
    raw = json.loads(read(root / "guardrail/guardrail.json"))
    assert len(raw["denied_topics"]) >= 2 and raw["blocked_words"]


def test_the_memory_namespace_is_the_same_string_in_terraform_and_in_code(root: Path) -> None:
    from servicing.memory.namespace import PREFERENCES_NAMESPACE_TEMPLATE

    variables = read(root / "infra/modules/memory/variables.tf")
    assert assigns(variables, "default", f'"{PREFERENCES_NAMESPACE_TEMPLATE}"')
