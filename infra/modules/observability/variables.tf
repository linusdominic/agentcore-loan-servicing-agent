variable "name_prefix" {
  description = "Prefix for alarm and topic names."
  type        = string
}

variable "function_names" {
  description = "Tool function names by group, for the error and latency alarms."
  type        = map(string)
}

variable "table_names" {
  description = "Table names by role, for the throttling alarms."
  type        = map(string)
}

variable "kms_key_arn" {
  description = "Key that encrypts the alert topic."
  type        = string
}

variable "alert_email_addresses" {
  description = "Addresses subscribed to the alert topic."
  type        = list(string)
  default     = []
}

variable "tool_latency_p99_ms" {
  description = "Alarm when a tool function's p99 duration stays above this for five minutes."
  type        = number
  default     = 2000
}

variable "tags" {
  description = "Tags added to every resource in this module."
  type        = map(string)
  default     = {}
}
