# ADR 0002: One copy of each rule, read by both environments

Status: accepted, 2026-11-28

## Context

The agent runs in two places: on AgentCore in AWS, and on a local stack for
development and CI. The parts that decide what is allowed are the parts that must not
differ between them. If CI evaluates one set of policies and production another, the
evaluation gate proves nothing about production.

## Decision

Four things exist once in the repository and are read by both environments.

| What | Where | Read in AWS by | Read locally by |
| --- | --- | --- | --- |
| Cedar policies | `policy/*.cedar` | `infra/modules/agentcore/policy.tf`, one `aws_bedrockagentcore_policy` per file | the gateway service, through `cedarpy` |
| Tool schemas | `toolspec/<Target>.json` | `infra/modules/agentcore/gateway.tf`, uploaded unchanged as each target's schema | the gateway service, as its MCP tool list |
| Guardrail definition | `guardrail/guardrail.json` | `infra/modules/guardrail`, which generates the Bedrock guardrail | `servicing.guardrails.local` |
| Tool code | `src/servicing/tools` | `infra/modules/tools`, as two Lambda functions | the same module, applied to the emulator |

Details that make this work:

- **One statement per policy file.** AgentCore stores one Cedar statement per policy
  resource, so the file is the unit. The file name is the policy name, and it is the
  name a denial reports.
- **One placeholder.** A policy names its gateway by ARN, and the ARN differs between
  environments. The files say `{{gateway_arn}}`; Terraform and the local gateway each
  substitute their own. Nothing else is templated.
- **The Cedar schema is generated from the tool schemas.** `servicing.policy.cedar_schema`
  builds one action per tool with a typed `context.input`, and the policies are
  validated against it at gateway start-up and in the unit tests. A policy that refers
  to an argument a tool does not have fails before anything is deployed.
- **The tool schema files use only what a gateway target accepts** (`type`,
  `properties`, `required`, `items`, `description`). The loader rejects anything else,
  so a file that works locally is a file the gateway will take.
- **The guardrail definition only uses entity types both engines know.** The definition
  loader rejects a PII type the local engine has no detector for, and a unit test checks
  each type against the Bedrock API model.

`tests/unit/test_single_source.py` holds the property. It fails if a tool has no
permit that names it, if a policy names an action that is not a tool, if Cedar appears
inline in Terraform, if a second directory of policy files appears, if the Lambda
entry points and the tool schema files disagree about which tools exist, or if the
Lambda package imports anything outside the standard library and boto3.

## Interfaces with two implementations

Where the service itself differs, the code has one interface and a setting that picks
the implementation:

| Interface | Setting | AWS | Local stack |
| --- | --- | --- | --- |
| `Model` | `AGENT_MODEL` | `BedrockModel` | `ScriptedModel` |
| `Guardrail` | `GUARDRAIL_BACKEND` | `BedrockGuardrail` (ApplyGuardrail) | `LocalGuardrail` |
| `SessionEvents` | none | AgentCore Memory events | AgentCore Memory events, served by the emulator |
| `PreferenceRecords` | `MEMORY_RECORDS_BACKEND` | AgentCore Memory records | a DynamoDB table |
| Span exporter | `TRACE_EXPORTER` | OTLP | JSON lines under `.run/traces/` |
| Token verification | `OIDC_DISCOVERY_URL` | a Cognito user pool | the emulator's Cognito user pool |

The same Terraform modules (`data`, `tools`, `identity`, `memory`) are applied to both.

## Consequences

- A policy change is a change to one file, reviewed once, tested by the unit tests and
  the evaluation gate, and then applied by Terraform.
- The local gateway has to reproduce AgentCore Policy's authorization model
  (principal type, action naming, `context.input`, claims as tags) rather than a
  simpler one of its own. `servicing/policy/engine.py` documents the model it follows.
- `SERVICING_ENV=local` refuses the Bedrock implementations and any AWS endpoint that
  is not the emulator, so a local process cannot be half-configured onto real AWS.
