output "table_names" {
  description = "Table names by role."
  value       = module.data.table_names
}

output "function_names" {
  description = "Tool function names by group: read, write."
  value       = module.tools.function_names
}

output "user_pool_id" {
  description = "Cognito user pool id."
  value       = module.identity.user_pool_id
}

output "client_id" {
  description = "App client whose tokens the stack accepts."
  value       = module.identity.client_id
}

output "other_client_id" {
  description = "App client whose tokens the stack must reject."
  value       = aws_cognito_user_pool_client.other_application.id
}

output "discovery_url" {
  description = "OIDC discovery URL of the user pool, as seen from inside the compose network."
  value       = "${var.emulator_endpoint}/${module.identity.user_pool_id}/.well-known/openid-configuration"
}

output "memory_id" {
  description = "AgentCore Memory id."
  value       = module.memory.memory_id
}

output "gateway_arn" {
  description = "ARN the local gateway presents as the Cedar resource. The gateway itself is a compose service."
  value       = "arn:aws:bedrock-agentcore:${var.region}:000000000000:gateway/${local.name_prefix}"
}
