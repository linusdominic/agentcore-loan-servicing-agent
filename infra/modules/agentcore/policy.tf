# AgentCore Policy: one policy resource per file in policy/, with the gateway's ARN
# written in where the file says {{gateway_arn}}. That placeholder is the only
# difference between what AWS evaluates and what the local gateway evaluates.

resource "aws_bedrockagentcore_policy_engine" "this" {
  name        = "${local.resource_name}_tool_policies"
  description = "Who may call which loan-servicing tool, with which arguments"
  tags        = var.tags
}

resource "aws_bedrockagentcore_policy" "this" {
  for_each = fileset(var.policy_dir, "*.cedar")

  name             = trimsuffix(each.value, ".cedar")
  description      = "policy/${each.value}"
  policy_engine_id = aws_bedrockagentcore_policy_engine.this.policy_engine_id

  # A policy that does not fit the gateway's tool schemas is refused at apply time.
  validation_mode = "FAIL_ON_ANY_FINDINGS"

  definition {
    cedar {
      statement = replace(
        file("${var.policy_dir}/${each.value}"),
        "{{gateway_arn}}",
        aws_bedrockagentcore_gateway.this.gateway_arn,
      )
    }
  }

  # Validation checks the policy against the gateway's tools, so the targets come first.
  depends_on = [aws_bedrockagentcore_gateway_target.tools]
}
