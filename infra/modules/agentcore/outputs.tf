output "agent_runtime_arn" {
  description = "Runtime ARN. Clients call InvokeAgentRuntime on it with a bearer token."
  value       = aws_bedrockagentcore_agent_runtime.this.agent_runtime_arn
}

output "agent_runtime_id" {
  description = "Runtime id."
  value       = aws_bedrockagentcore_agent_runtime.this.agent_runtime_id
}

output "agent_runtime_endpoint_arn" {
  description = "ARN of the endpoint that serves traffic."
  value       = aws_bedrockagentcore_agent_runtime_endpoint.live.agent_runtime_endpoint_arn
}

output "workload_identity_arn" {
  description = "AgentCore Identity workload identity created for the runtime."
  value       = one(aws_bedrockagentcore_agent_runtime.this.workload_identity_details[*].workload_identity_arn)
}

output "ecr_repository_url" {
  description = "Repository to push the agent image to before applying a new image_tag."
  value       = aws_ecr_repository.agent.repository_url
}

output "gateway_url" {
  description = "MCP endpoint of the tool gateway."
  value       = aws_bedrockagentcore_gateway.this.gateway_url
}

output "gateway_arn" {
  description = "Gateway ARN, the resource every Cedar policy names."
  value       = aws_bedrockagentcore_gateway.this.gateway_arn
}

output "policy_engine_arn" {
  description = "Policy engine attached to the gateway."
  value       = aws_bedrockagentcore_policy_engine.this.policy_engine_arn
}

output "policy_names" {
  description = "Policies loaded from the policy directory."
  value       = sort([for policy in aws_bedrockagentcore_policy.this : policy.name])
}
