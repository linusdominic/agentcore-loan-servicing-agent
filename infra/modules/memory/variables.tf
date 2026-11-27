variable "name" {
  description = "Memory name: a letter, then letters, digits or underscores."
  type        = string

  validation {
    condition     = can(regex("^[a-zA-Z][a-zA-Z0-9_]{0,47}$", var.name))
    error_message = "name must start with a letter and contain only letters, digits and underscores (48 at most)."
  }
}

variable "event_expiry_days" {
  description = "Days a short-term event is kept."
  type        = number
  default     = 30
}

variable "kms_key_arn" {
  description = "Key that encrypts the memory. null uses an AWS-owned key."
  type        = string
  default     = null
}

variable "enable_preference_strategy" {
  description = "Create the long-term strategy that extracts borrower preferences from session events."
  type        = bool
  default     = true
}

variable "preferences_namespace_template" {
  description = "Namespace long-term preference records are written to. {actorId} is filled in by AgentCore."
  type        = string
  default     = "/borrowers/{actorId}/preferences"
}

variable "tags" {
  description = "Tags added to every resource in this module."
  type        = map(string)
  default     = {}
}
