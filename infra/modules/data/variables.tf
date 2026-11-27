variable "name_prefix" {
  description = "Prefix for every table name, for example loan-servicing-prod."
  type        = string
}

variable "deletion_protection" {
  description = "Protect the tables from deletion. Off only in throwaway environments."
  type        = bool
  default     = true
}

variable "kms_deletion_window_days" {
  description = "Waiting period before a scheduled key deletion takes effect."
  type        = number
  default     = 30
}

variable "tags" {
  description = "Tags added to every resource in this module."
  type        = map(string)
  default     = {}
}
