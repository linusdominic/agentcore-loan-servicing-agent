# AgentCore Runtime: the container built from the Dockerfile at the repository root.
# The Runtime validates the caller's JWT before the container sees the request, and
# forwards the Authorization header so the agent can pass the same token to the
# gateway. The agent never mints or widens an identity of its own.

resource "aws_ecr_repository" "agent" {
  name                 = "${var.name_prefix}-agent"
  image_tag_mutability = "IMMUTABLE"

  image_scanning_configuration {
    scan_on_push = true
  }

  encryption_configuration {
    encryption_type = "KMS"
    kms_key         = var.kms_key_arn
  }

  tags = var.tags
}

resource "aws_iam_role" "runtime" {
  name               = "${var.name_prefix}-agent-runtime"
  description        = "Execution role of the loan-servicing agent runtime"
  assume_role_policy = data.aws_iam_policy_document.assume.json
  tags               = var.tags
}

data "aws_iam_policy_document" "runtime" {
  statement {
    sid       = "PullAgentImage"
    effect    = "Allow"
    actions   = ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]
    resources = [aws_ecr_repository.agent.arn]
  }

  statement {
    sid     = "EcrLogin"
    effect  = "Allow"
    actions = ["ecr:GetAuthorizationToken"]
    # GetAuthorizationToken does not support resource-level permissions.
    resources = ["*"]
  }

  statement {
    sid       = "WriteRuntimeLogs"
    effect    = "Allow"
    actions   = ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams"]
    resources = ["arn:${local.partition}:logs:${local.region}:${local.account_id}:log-group:/aws/bedrock-agentcore/runtimes/*"]
  }

  statement {
    sid       = "InvokeTheModel"
    effect    = "Allow"
    actions   = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"]
    resources = var.bedrock_model_arns
  }

  statement {
    sid       = "ApplyTheGuardrail"
    effect    = "Allow"
    actions   = ["bedrock:ApplyGuardrail"]
    resources = [var.guardrail_arn]
  }

  statement {
    sid    = "UseAgentMemory"
    effect = "Allow"
    actions = [
      "bedrock-agentcore:CreateEvent",
      "bedrock-agentcore:ListEvents",
      "bedrock-agentcore:BatchCreateMemoryRecords",
      "bedrock-agentcore:ListMemoryRecords",
    ]
    resources = [var.memory_arn]
  }

  # Append-only: the runtime can add an audit record and can do nothing else to the table.
  statement {
    sid       = "AppendAuditRecords"
    effect    = "Allow"
    actions   = ["dynamodb:PutItem"]
    resources = [var.audit_table_arn]
  }

  statement {
    sid       = "UseTableKey"
    effect    = "Allow"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey"]
    resources = [var.kms_key_arn]
  }
}

resource "aws_iam_role_policy" "runtime" {
  name   = "runtime"
  role   = aws_iam_role.runtime.id
  policy = data.aws_iam_policy_document.runtime.json
}

resource "aws_bedrockagentcore_agent_runtime" "this" {
  agent_runtime_name = "${local.resource_name}_agent"
  description        = "Loan-servicing agent (Strands) for Wren Street Lending"
  role_arn           = aws_iam_role.runtime.arn

  agent_runtime_artifact {
    container_configuration {
      container_uri = "${aws_ecr_repository.agent.repository_url}:${var.image_tag}"
    }
  }

  network_configuration {
    network_mode = "PUBLIC"
  }

  protocol_configuration {
    server_protocol = "HTTP"
  }

  authorizer_configuration {
    custom_jwt_authorizer {
      discovery_url    = var.oidc_discovery_url
      allowed_audience = var.oidc_allowed_audiences
    }
  }

  # Without this the container would not receive the caller's token and could not
  # present it to the gateway.
  request_header_configuration {
    request_header_allowlist = ["Authorization"]
  }

  environment_variables = {
    SERVICING_ENV               = "aws"
    AGENT_MODEL                 = "bedrock"
    BEDROCK_MODEL_ID            = var.bedrock_model_id
    GATEWAY_URL                 = aws_bedrockagentcore_gateway.this.gateway_url
    OIDC_DISCOVERY_URL          = var.oidc_discovery_url
    OIDC_ALLOWED_AUDIENCES      = join(",", var.oidc_allowed_audiences)
    GUARDRAIL_BACKEND           = "bedrock"
    GUARDRAIL_ID                = var.guardrail_id
    GUARDRAIL_VERSION           = var.guardrail_version
    MEMORY_ID                   = var.memory_id
    MEMORY_RECORDS_BACKEND      = "agentcore"
    AUDIT_TABLE                 = var.audit_table_name
    TRACE_EXPORTER              = "otlp"
    OTEL_EXPORTER_OTLP_ENDPOINT = var.otlp_endpoint
    OTEL_SERVICE_NAME           = "loan-servicing-agent"
    AGENT_MAX_TURNS             = tostring(var.max_turns)
    AGENT_MAX_TOTAL_TOKENS      = tostring(var.max_total_tokens)
    AGENT_TIME_BUDGET_SECONDS   = tostring(var.time_budget_seconds)
  }

  tags = var.tags

  depends_on = [aws_iam_role_policy.runtime]
}

# Callers invoke the endpoint, not the runtime version, so a new version is released
# by moving the endpoint and rolled back the same way.
resource "aws_bedrockagentcore_agent_runtime_endpoint" "live" {
  name                  = "live"
  description           = "The version of the agent that serves traffic"
  agent_runtime_id      = aws_bedrockagentcore_agent_runtime.this.agent_runtime_id
  agent_runtime_version = aws_bedrockagentcore_agent_runtime.this.agent_runtime_version
  tags                  = var.tags
}
