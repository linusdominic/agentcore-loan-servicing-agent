# Alarms on the parts of the request path this stack owns outright: the tool functions
# and the tables. Traces of the agent itself (every model call and every tool call) are
# exported by the runtime over OTLP; see TRACE_EXPORTER in modules/agentcore/runtime.tf.

resource "aws_sns_topic" "alerts" {
  name              = "${var.name_prefix}-alerts"
  kms_master_key_id = var.kms_key_arn
  tags              = var.tags
}

resource "aws_sns_topic_subscription" "email" {
  for_each = toset(var.alert_email_addresses)

  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = each.value
}

# A tool function that raises is a tool the agent cannot use. One error is worth a look.
resource "aws_cloudwatch_metric_alarm" "tool_errors" {
  for_each = var.function_names

  alarm_name          = "${each.value}-errors"
  alarm_description   = "The ${each.key} tool function raised an unhandled error"
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  statistic           = "Sum"
  period              = 60
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"

  dimensions = {
    FunctionName = each.value
  }

  alarm_actions = [aws_sns_topic.alerts.arn]
  ok_actions    = [aws_sns_topic.alerts.arn]
  tags          = var.tags
}

# Tool latency is model latency the borrower waits through, once per step.
resource "aws_cloudwatch_metric_alarm" "tool_latency" {
  for_each = var.function_names

  alarm_name          = "${each.value}-p99-duration"
  alarm_description   = "p99 duration of the ${each.key} tool function is above ${var.tool_latency_p99_ms} ms"
  namespace           = "AWS/Lambda"
  metric_name         = "Duration"
  extended_statistic  = "p99"
  period              = 60
  evaluation_periods  = 5
  threshold           = var.tool_latency_p99_ms
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"

  dimensions = {
    FunctionName = each.value
  }

  alarm_actions = [aws_sns_topic.alerts.arn]
  tags          = var.tags
}

resource "aws_cloudwatch_metric_alarm" "table_throttles" {
  for_each = var.table_names

  alarm_name          = "${each.value}-throttled-requests"
  alarm_description   = "Requests to the ${each.key} table are being throttled"
  namespace           = "AWS/DynamoDB"
  metric_name         = "ThrottledRequests"
  statistic           = "Sum"
  period              = 60
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"

  dimensions = {
    TableName = each.value
  }

  alarm_actions = [aws_sns_topic.alerts.arn]
  tags          = var.tags
}
