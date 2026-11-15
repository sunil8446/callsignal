variable "project_id" {
  type        = string
  description = "GCP project to deploy into."
}

variable "region" {
  type    = string
  default = "us-central1"
}

variable "bq_location" {
  type    = string
  default = "US"
}

variable "billing_account_id" {
  type        = string
  description = "Billing account for the budget alert (format XXXXXX-XXXXXX-XXXXXX)."
}

variable "budget_usd" {
  type    = number
  default = 5
}

variable "budget_alert_emails" {
  type        = list(string)
  default     = []
  description = "Extra emails for budget alerts (billing admins are always notified)."
}

variable "github_repository" {
  type        = string
  description = "owner/name allowed to deploy through Workload Identity Federation."
  default     = "sunil8446/callsignal"
}

variable "image" {
  type        = string
  description = "Initial container image; CI deploys new revisions afterwards."
  default     = "us-docker.pkg.dev/cloudrun/container/hello"
}

variable "allow_unauthenticated" {
  type        = bool
  default     = false
  description = "Expose the API publicly. Keep false unless the demo needs it."
}
