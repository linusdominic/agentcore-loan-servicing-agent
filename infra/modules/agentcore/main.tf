# Everything Amazon Bedrock AgentCore hosts for this agent:
#
#   runtime.tf   the agent container behind a JWT authorizer
#   gateway.tf   the MCP gateway and its Lambda targets
#   policy.tf    the policy engine and one policy per file in policy/
#
# The local stack replaces these three with the same container, a gateway service from
# this repository and the same policy files evaluated by the same Cedar engine.

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}
data "aws_region" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition
  region     = data.aws_region.current.region

  # AgentCore resource names allow letters, digits and underscores.
  resource_name = replace(var.name_prefix, "-", "_")
}

# AgentCore assumes these roles on the account's behalf. The conditions stop another
# account's AgentCore resources from using them.
data "aws_iam_policy_document" "assume" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["bedrock-agentcore.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }

    condition {
      test     = "ArnLike"
      variable = "aws:SourceArn"
      values   = ["arn:${local.partition}:bedrock-agentcore:${local.region}:${local.account_id}:*"]
    }
  }
}
