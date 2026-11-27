output "agent_runtime_arn" {
  description = "Runtime ARN. Invoke it with a Cognito ID token as the bearer token."
  value       = module.agentcore.agent_runtime_arn
}

output "agent_runtime_endpoint_arn" {
  description = "Endpoint that serves traffic."
  value       = module.agentcore.agent_runtime_endpoint_arn
}

output "ecr_repository_url" {
  description = "Where to push the agent image."
  value       = module.agentcore.ecr_repository_url
}

output "gateway_url" {
  description = "MCP endpoint of the tool gateway."
  value       = module.agentcore.gateway_url
}

output "policy_names" {
  description = "Cedar policies loaded from policy/."
  value       = module.agentcore.policy_names
}

output "user_pool_id" {
  description = "Cognito user pool."
  value       = module.identity.user_pool_id
}

output "client_id" {
  description = "App client callers sign in to."
  value       = module.identity.client_id
}

output "guardrail_version" {
  description = "Published guardrail version the runtime applies."
  value       = module.guardrail.guardrail_version
}

output "workload_identity_arn" {
  description = "AgentCore Identity workload identity of the runtime."
  value       = module.agentcore.workload_identity_arn
}
