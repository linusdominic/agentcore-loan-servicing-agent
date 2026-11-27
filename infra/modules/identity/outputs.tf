output "user_pool_id" {
  description = "User pool id."
  value       = aws_cognito_user_pool.this.id
}

output "user_pool_arn" {
  description = "User pool ARN."
  value       = aws_cognito_user_pool.this.arn
}

output "client_id" {
  description = "App client id. This is the `aud` claim of the ID tokens the stack accepts."
  value       = aws_cognito_user_pool_client.agent.id
}

output "discovery_url" {
  description = "OIDC discovery URL of the user pool on AWS."
  value       = "https://${aws_cognito_user_pool.this.endpoint}/.well-known/openid-configuration"
}
