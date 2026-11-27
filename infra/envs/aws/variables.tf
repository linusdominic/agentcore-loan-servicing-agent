variable "aws_account_id" {
  description = "The one account this root may be applied to."
  type        = string

  validation {
    condition     = can(regex("^[0-9]{12}$", var.aws_account_id)) && var.aws_account_id != "000000000000"
    error_message = "aws_account_id must be a real 12-digit account id."
  }
}

variable "region" {
  description = "AWS region. AgentCore, the Bedrock model and the guardrail must all be available in it."
  type        = string
  default     = "us-east-1"
}

variable "environment" {
  description = "Environment name."
  type        = string

  validation {
    condition     = contains(["dev", "staging", "prod"], var.environment)
    error_message = "environment must be dev, staging or prod."
  }
}

variable "owner" {
  description = "Team that owns the stack, for the Owner tag."
  type        = string
  default     = "loan-servicing"
}

variable "image_tag" {
  description = "Tag of the agent image to run. Push it to the ECR repository first (see the README)."
  type        = string
}

variable "bedrock_model_id" {
  description = "Bedrock inference profile or model id the agent uses."
  type        = string
}

variable "bedrock_model_arns" {
  description = "ARNs the runtime may invoke: the inference profile and the foundation models it routes to."
  type        = list(string)
}

variable "otlp_endpoint" {
  description = "OTLP/HTTP endpoint for traces, for example an AWS Distro for OpenTelemetry collector."
  type        = string
}

variable "policy_engine_mode" {
  description = "ENFORCE in every environment that holds real borrower data. LOG_ONLY is for trying a policy change against live traffic first."
  type        = string
  default     = "ENFORCE"
}

variable "alert_email_addresses" {
  description = "Addresses that receive alarm notifications."
  type        = list(string)
  default     = []
}

variable "lambda_architecture" {
  description = "Architecture the tool functions run on."
  type        = string
  default     = "arm64"
}

variable "build_dir" {
  description = "Directory holding tools.zip, built by `make build`."
  type        = string
  default     = "../../../build"
}
