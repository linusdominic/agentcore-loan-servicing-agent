output "guardrail_id" {
  description = "Guardrail id, passed to the runtime as GUARDRAIL_ID."
  value       = aws_bedrock_guardrail.this.guardrail_id
}

output "guardrail_arn" {
  description = "Guardrail ARN."
  value       = aws_bedrock_guardrail.this.guardrail_arn
}

output "guardrail_version" {
  description = "Published version, passed to the runtime as GUARDRAIL_VERSION."
  value       = aws_bedrock_guardrail_version.this.version
}
