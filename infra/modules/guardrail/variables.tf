variable "name_prefix" {
  description = "Prefix for the guardrail name."
  type        = string
}

variable "definition_path" {
  description = "Path to guardrail/guardrail.json, the definition the local guardrail engine also reads."
  type        = string
}

variable "kms_key_arn" {
  description = "Key that encrypts the guardrail configuration."
  type        = string
}

variable "tags" {
  description = "Tags added to every resource in this module."
  type        = map(string)
  default     = {}
}
