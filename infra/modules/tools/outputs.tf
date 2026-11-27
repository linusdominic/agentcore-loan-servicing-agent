output "function_names" {
  description = "Function names by tool group: read, write."
  value       = { for key, function in aws_lambda_function.this : key => function.function_name }
}

output "function_arns" {
  description = "Function ARNs by tool group: read, write."
  value       = { for key, function in aws_lambda_function.this : key => function.arn }
}

output "log_group_names" {
  description = "Log group names by tool group: read, write."
  value       = { for key, group in aws_cloudwatch_log_group.this : key => group.name }
}
