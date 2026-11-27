# The system of record and the agent's own stores. Every table is on-demand, encrypted
# with one customer-managed key, and recoverable to a point in time.
#
# The three servicing tables share a partition key, borrower_id. A caller who may act
# for one borrower can only form keys inside that borrower's partition.

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}
data "aws_region" "current" {}

data "aws_iam_policy_document" "key" {
  statement {
    sid       = "DelegateToIam"
    effect    = "Allow"
    actions   = ["kms:*"]
    resources = ["*"]

    principals {
      type        = "AWS"
      identifiers = ["arn:${data.aws_partition.current.partition}:iam::${data.aws_caller_identity.current.account_id}:root"]
    }
  }

  statement {
    sid       = "CloudWatchLogsEncryptsLogGroups"
    effect    = "Allow"
    actions   = ["kms:Encrypt", "kms:Decrypt", "kms:ReEncrypt*", "kms:GenerateDataKey*", "kms:DescribeKey"]
    resources = ["*"]

    principals {
      type        = "Service"
      identifiers = ["logs.${data.aws_region.current.region}.amazonaws.com"]
    }

    condition {
      test     = "ArnLike"
      variable = "kms:EncryptionContext:aws:logs:arn"
      values   = ["arn:${data.aws_partition.current.partition}:logs:${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}:log-group:*"]
    }
  }
}

resource "aws_kms_key" "data" {
  description             = "${var.name_prefix}: loan servicing tables, agent memory and logs"
  enable_key_rotation     = true
  deletion_window_in_days = var.kms_deletion_window_days
  policy                  = data.aws_iam_policy_document.key.json
  tags                    = var.tags
}

resource "aws_kms_alias" "data" {
  name          = "alias/${var.name_prefix}-data"
  target_key_id = aws_kms_key.data.key_id
}

locals {
  # table => sort key. The partition key is borrower_id unless stated otherwise.
  servicing_tables = {
    loans    = "loan_id"
    payments = "payment_id"
    hardship = "request_id"
  }
}

resource "aws_dynamodb_table" "servicing" {
  for_each = local.servicing_tables

  name                        = "${var.name_prefix}-${each.key}"
  billing_mode                = "PAY_PER_REQUEST"
  hash_key                    = "borrower_id"
  range_key                   = each.value
  deletion_protection_enabled = var.deletion_protection

  attribute {
    name = "borrower_id"
    type = "S"
  }

  attribute {
    name = each.value
    type = "S"
  }

  point_in_time_recovery {
    enabled = true
  }

  server_side_encryption {
    enabled     = true
    kms_key_arn = aws_kms_key.data.arn
  }

  tags = merge(var.tags, { DataClass = "customer-financial" })
}

# One item per tool call the agent made. Written with a condition that the item does
# not exist; the runtime's role has PutItem on this table and nothing else.
resource "aws_dynamodb_table" "audit" {
  name                        = "${var.name_prefix}-tool-audit"
  billing_mode                = "PAY_PER_REQUEST"
  hash_key                    = "session_id"
  range_key                   = "entry_id"
  deletion_protection_enabled = var.deletion_protection

  attribute {
    name = "session_id"
    type = "S"
  }

  attribute {
    name = "entry_id"
    type = "S"
  }

  point_in_time_recovery {
    enabled = true
  }

  server_side_encryption {
    enabled     = true
    kms_key_arn = aws_kms_key.data.arn
  }

  tags = merge(var.tags, { DataClass = "audit" })
}

# Long-term preference records for stacks where AgentCore Memory's record API is not
# available. Keyed by the same namespace string AgentCore Memory uses.
resource "aws_dynamodb_table" "memory_records" {
  name                        = "${var.name_prefix}-memory-records"
  billing_mode                = "PAY_PER_REQUEST"
  hash_key                    = "namespace"
  range_key                   = "record_key"
  deletion_protection_enabled = var.deletion_protection

  attribute {
    name = "namespace"
    type = "S"
  }

  attribute {
    name = "record_key"
    type = "S"
  }

  point_in_time_recovery {
    enabled = true
  }

  server_side_encryption {
    enabled     = true
    kms_key_arn = aws_kms_key.data.arn
  }

  tags = merge(var.tags, { DataClass = "customer-preferences" })
}
