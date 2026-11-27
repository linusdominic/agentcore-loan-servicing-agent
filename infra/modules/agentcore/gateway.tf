# AgentCore Gateway: the tools, served to the agent as MCP. Each target is one Lambda
# function with one tool schema file from toolspec/. The gateway verifies the caller's
# JWT itself and asks the policy engine about every tool call before it invokes a
# function.

resource "aws_s3_bucket" "toolspec" {
  bucket = "${var.name_prefix}-toolspec-${local.account_id}"
  tags   = var.tags
}

resource "aws_s3_bucket_public_access_block" "toolspec" {
  bucket = aws_s3_bucket.toolspec.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "toolspec" {
  bucket = aws_s3_bucket.toolspec.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "toolspec" {
  bucket = aws_s3_bucket.toolspec.id

  rule {
    bucket_key_enabled = true

    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = var.kms_key_arn
    }
  }
}

# The tool schema files, uploaded byte for byte.
resource "aws_s3_object" "toolspec" {
  for_each = var.target_function_arns

  bucket       = aws_s3_bucket.toolspec.id
  key          = "${each.key}.json"
  source       = "${var.toolspec_dir}/${each.key}.json"
  source_hash  = filemd5("${var.toolspec_dir}/${each.key}.json")
  content_type = "application/json"

  depends_on = [aws_s3_bucket_server_side_encryption_configuration.toolspec]
}

resource "aws_iam_role" "gateway" {
  name               = "${var.name_prefix}-tool-gateway"
  description        = "Role the tool gateway uses to read tool schemas, evaluate policy and invoke the tool functions"
  assume_role_policy = data.aws_iam_policy_document.assume.json
  tags               = var.tags
}

data "aws_iam_policy_document" "gateway" {
  statement {
    sid       = "InvokeToolFunctions"
    effect    = "Allow"
    actions   = ["lambda:InvokeFunction"]
    resources = values(var.target_function_arns)
  }

  statement {
    sid       = "ReadToolSchemas"
    effect    = "Allow"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.toolspec.arn}/*"]
  }

  statement {
    sid       = "DecryptToolSchemas"
    effect    = "Allow"
    actions   = ["kms:Decrypt"]
    resources = [var.kms_key_arn]
  }

  statement {
    sid    = "EvaluatePolicy"
    effect = "Allow"
    actions = [
      "bedrock-agentcore:GetPolicyEngine",
      "bedrock-agentcore:AuthorizeAction",
      "bedrock-agentcore:PartiallyAuthorizeActions",
    ]
    resources = [
      aws_bedrockagentcore_policy_engine.this.policy_engine_arn,
      "arn:${local.partition}:bedrock-agentcore:${local.region}:${local.account_id}:gateway/*",
    ]
  }
}

resource "aws_iam_role_policy" "gateway" {
  name   = "gateway"
  role   = aws_iam_role.gateway.id
  policy = data.aws_iam_policy_document.gateway.json
}

resource "aws_bedrockagentcore_gateway" "this" {
  name        = "${var.name_prefix}-tools"
  description = "Loan servicing tools as MCP, behind JWT authorization and Cedar policy"
  role_arn    = aws_iam_role.gateway.arn
  kms_key_arn = var.kms_key_arn

  protocol_type   = "MCP"
  authorizer_type = "CUSTOM_JWT"

  authorizer_configuration {
    custom_jwt_authorizer {
      discovery_url    = var.oidc_discovery_url
      allowed_audience = var.oidc_allowed_audiences
    }
  }

  policy_engine_configuration {
    arn  = aws_bedrockagentcore_policy_engine.this.policy_engine_arn
    mode = var.policy_engine_mode
  }

  tags = var.tags

  depends_on = [aws_iam_role_policy.gateway]
}

resource "aws_bedrockagentcore_gateway_target" "tools" {
  for_each = var.target_function_arns

  # The target name is the prefix of every tool name: LoanRead___get_loan. The Cedar
  # policies name actions that way, so the target names here are part of the contract.
  name               = each.key
  description        = "Tools in toolspec/${each.key}.json"
  gateway_identifier = aws_bedrockagentcore_gateway.this.gateway_id

  credential_provider_configuration {
    gateway_iam_role {}
  }

  target_configuration {
    mcp {
      lambda {
        lambda_arn = each.value

        tool_schema {
          s3 {
            uri                     = "s3://${aws_s3_bucket.toolspec.id}/${aws_s3_object.toolspec[each.key].key}"
            bucket_owner_account_id = local.account_id
          }
        }
      }
    }
  }
}
