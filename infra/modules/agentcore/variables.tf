variable "name_prefix" {
  description = "Prefix for resource names, for example loan-servicing-prod."
  type        = string
}

variable "image_tag" {
  description = "Tag of the agent image in the ECR repository this module creates. Tags are immutable."
  type        = string
}

variable "oidc_discovery_url" {
  description = "OIDC discovery URL of the identity provider. The runtime and the gateway both authorize against it."
  type        = string
}

variable "oidc_allowed_audiences" {
  description = "Audiences (app client ids) whose tokens are accepted."
  type        = list(string)
}

variable "policy_dir" {
  description = "Directory of Cedar policies, one statement per file. The local gateway evaluates the same files."
  type        = string
}

variable "toolspec_dir" {
  description = "Directory of tool schema files, one per gateway target. The local gateway serves the same files."
  type        = string
}

variable "target_function_arns" {
  description = "Lambda function ARN for each gateway target. Keys are target names and must match the files in toolspec_dir."
  type        = map(string)
}

variable "policy_engine_mode" {
  description = "ENFORCE denies what the policies deny. LOG_ONLY records decisions without enforcing them."
  type        = string
  default     = "ENFORCE"

  validation {
    condition     = contains(["ENFORCE", "LOG_ONLY"], var.policy_engine_mode)
    error_message = "policy_engine_mode must be ENFORCE or LOG_ONLY."
  }
}

variable "bedrock_model_id" {
  description = "Bedrock model or inference profile id the agent uses."
  type        = string
}

variable "bedrock_model_arns" {
  description = "ARNs the runtime may invoke: the inference profile and the foundation models behind it."
  type        = list(string)
}

variable "guardrail_id" {
  description = "Bedrock guardrail id."
  type        = string
}

variable "guardrail_arn" {
  description = "Bedrock guardrail ARN."
  type        = string
}

variable "guardrail_version" {
  description = "Bedrock guardrail version the runtime applies."
  type        = string
}

variable "memory_id" {
  description = "AgentCore Memory id."
  type        = string
}

variable "memory_arn" {
  description = "AgentCore Memory ARN."
  type        = string
}

variable "audit_table_name" {
  description = "Tool audit table name."
  type        = string
}

variable "audit_table_arn" {
  description = "Tool audit table ARN."
  type        = string
}

variable "kms_key_arn" {
  description = "Key that encrypts the tables, the image repository and the tool schema bucket."
  type        = string
}

variable "otlp_endpoint" {
  description = "OTLP/HTTP endpoint the runtime sends traces to, for example an AWS Distro for OpenTelemetry collector."
  type        = string
}

variable "max_turns" {
  description = "Step limit for one invocation."
  type        = number
  default     = 8
}

variable "max_total_tokens" {
  description = "Token budget for one invocation."
  type        = number
  default     = 20000
}

variable "time_budget_seconds" {
  description = "Time budget for one invocation."
  type        = number
  default     = 30
}

variable "tags" {
  description = "Tags added to every resource in this module."
  type        = map(string)
  default     = {}
}
