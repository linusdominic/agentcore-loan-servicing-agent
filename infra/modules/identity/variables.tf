variable "name_prefix" {
  description = "Prefix for the user pool and client names."
  type        = string
}

variable "deletion_protection" {
  description = "Protect the user pool from deletion."
  type        = bool
  default     = true
}

variable "id_token_validity_minutes" {
  description = "Lifetime of an ID token, 5 to 1440 minutes."
  type        = number
  default     = 60

  validation {
    condition     = var.id_token_validity_minutes >= 5 && var.id_token_validity_minutes <= 1440
    error_message = "id_token_validity_minutes must be between 5 and 1440."
  }
}

variable "allow_password_auth" {
  description = "Allow the USER_PASSWORD_AUTH flow. For test stacks; production clients use SRP."
  type        = bool
  default     = false
}

variable "tags" {
  description = "Tags added to every resource in this module."
  type        = map(string)
  default     = {}
}
