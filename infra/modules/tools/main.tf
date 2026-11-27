# The tools, as two Lambda functions from one package. They are separate functions so
# that they can have separate roles: the read function's role has no write action on
# any table. The gateway targets in modules/agentcore point at these functions; the
# tool schemas they serve are the files in toolspec/.

locals {
  functions = {
    read = {
      handler     = "servicing.tools.handler.read_handler"
      description = "Loan servicing read tools: list_loans, get_loan, get_payment_history, quote_payoff"
    }
    write = {
      handler     = "servicing.tools.handler.write_handler"
      description = "Loan servicing write tools: schedule_payment, request_hardship_plan, approve_hardship_plan"
    }
  }
}

data "aws_iam_policy_document" "assume" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_cloudwatch_log_group" "this" {
  for_each = local.functions

  name              = "/aws/lambda/${var.name_prefix}-loan-${each.key}"
  retention_in_days = var.log_retention_days
  kms_key_id        = var.kms_key_arn
  tags              = var.tags
}

resource "aws_iam_role" "this" {
  for_each = local.functions

  name               = "${var.name_prefix}-loan-${each.key}"
  description        = "Execution role for the loan ${each.key} tools"
  assume_role_policy = data.aws_iam_policy_document.assume.json
  tags               = var.tags
}

data "aws_iam_policy_document" "logging" {
  for_each = local.functions

  statement {
    sid       = "WriteOwnLogGroup"
    effect    = "Allow"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.this[each.key].arn}:*"]
  }

  dynamic "statement" {
    for_each = var.tracing_mode == "Active" ? [1] : []

    content {
      sid     = "SendTraces"
      effect  = "Allow"
      actions = ["xray:PutTraceSegments", "xray:PutTelemetryRecords"]
      # X-Ray write actions do not support resource-level permissions.
      resources = ["*"]
    }
  }
}

resource "aws_iam_role_policy" "logging" {
  for_each = local.functions

  name   = "logging"
  role   = aws_iam_role.this[each.key].id
  policy = data.aws_iam_policy_document.logging[each.key].json
}

data "aws_iam_policy_document" "read" {
  statement {
    sid       = "ReadServicingTables"
    effect    = "Allow"
    actions   = ["dynamodb:GetItem", "dynamodb:Query"]
    resources = [var.table_arns["loans"], var.table_arns["payments"], var.table_arns["hardship"]]
  }

  statement {
    sid       = "DecryptTableData"
    effect    = "Allow"
    actions   = ["kms:Decrypt"]
    resources = [var.kms_key_arn]
  }
}

data "aws_iam_policy_document" "write" {
  statement {
    sid       = "ReadServicingTables"
    effect    = "Allow"
    actions   = ["dynamodb:GetItem", "dynamodb:Query"]
    resources = [var.table_arns["loans"], var.table_arns["payments"], var.table_arns["hardship"]]
  }

  statement {
    sid       = "CreatePaymentsAndRequests"
    effect    = "Allow"
    actions   = ["dynamodb:PutItem"]
    resources = [var.table_arns["payments"], var.table_arns["hardship"]]
  }

  statement {
    sid       = "ApproveHardshipRequest"
    effect    = "Allow"
    actions   = ["dynamodb:UpdateItem"]
    resources = [var.table_arns["hardship"], var.table_arns["loans"]]
  }

  statement {
    sid       = "UseTableKey"
    effect    = "Allow"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey"]
    resources = [var.kms_key_arn]
  }
}

resource "aws_iam_role_policy" "tables" {
  for_each = local.functions

  name   = "tables"
  role   = aws_iam_role.this[each.key].id
  policy = each.key == "read" ? data.aws_iam_policy_document.read.json : data.aws_iam_policy_document.write.json
}

resource "aws_lambda_function" "this" {
  for_each = local.functions

  function_name = "${var.name_prefix}-loan-${each.key}"
  description   = each.value.description
  role          = aws_iam_role.this[each.key].arn

  runtime       = "python3.12"
  handler       = each.value.handler
  architectures = [var.architecture]
  memory_size   = var.memory_mb
  timeout       = var.timeout_seconds

  filename         = var.package_path
  source_code_hash = filebase64sha256(var.package_path)
  kms_key_arn      = var.kms_key_arn

  environment {
    variables = {
      LOANS_TABLE    = var.table_names["loans"]
      PAYMENTS_TABLE = var.table_names["payments"]
      HARDSHIP_TABLE = var.table_names["hardship"]
    }
  }

  tracing_config {
    mode = var.tracing_mode
  }

  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.this[each.key].name
  }

  tags = var.tags

  # The role must be able to log before the first invocation.
  depends_on = [aws_iam_role_policy.logging, aws_iam_role_policy.tables]
}
