output "kms_key_arn" {
  description = "Key that encrypts the tables."
  value       = aws_kms_key.data.arn
}

output "table_names" {
  description = "Table names by role: loans, payments, hardship, audit, memory_records."
  value = merge(
    { for key, table in aws_dynamodb_table.servicing : key => table.name },
    { audit = aws_dynamodb_table.audit.name, memory_records = aws_dynamodb_table.memory_records.name },
  )
}

output "table_arns" {
  description = "Table ARNs by role: loans, payments, hardship, audit, memory_records."
  value = merge(
    { for key, table in aws_dynamodb_table.servicing : key => table.arn },
    { audit = aws_dynamodb_table.audit.arn, memory_records = aws_dynamodb_table.memory_records.arn },
  )
}
