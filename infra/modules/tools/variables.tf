variable "name_prefix" {
  description = "Prefix for function, role and log group names."
  type        = string
}

variable "package_path" {
  description = "Path to tools.zip, built by scripts/build_lambdas.py."
  type        = string
}

variable "architecture" {
  description = "CPU architecture the functions run on."
  type        = string

  validation {
    condition     = contains(["arm64", "x86_64"], var.architecture)
    error_message = "architecture must be arm64 or x86_64."
  }
}

variable "table_names" {
  description = "Table names by role; needs loans, payments and hardship."
  type        = map(string)
}

variable "table_arns" {
  description = "Table ARNs by role; needs loans, payments and hardship."
  type        = map(string)
}

variable "kms_key_arn" {
  description = "Key that encrypts the tables and the log groups."
  type        = string
}

variable "memory_mb" {
  description = "Memory for each function."
  type        = number
  default     = 256
}

variable "timeout_seconds" {
  description = "Timeout for each function."
  type        = number
  default     = 10
}

variable "log_retention_days" {
  description = "CloudWatch Logs retention."
  type        = number
  default     = 365
}

variable "tracing_mode" {
  description = "X-Ray tracing mode."
  type        = string
  default     = "Active"

  validation {
    condition     = contains(["Active", "PassThrough"], var.tracing_mode)
    error_message = "tracing_mode must be Active or PassThrough."
  }
}

variable "tags" {
  description = "Tags added to every resource in this module."
  type        = map(string)
  default     = {}
}
