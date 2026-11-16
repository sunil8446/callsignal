variable "project_id" {
  type        = string
  description = "GCP project to deploy into."
}

variable "region" {
  type    = string
  default = "us-central1"
}

variable "bq_location" {
  type        = string
  default     = "us-central1"
  description = "BigQuery + raw bucket location. A single US region keeps Cloud Storage inside the always-free tier (the US multi-region is not)."
}

variable "pipeline_schedule_enabled" {
  type        = bool
  default     = false
  description = "Run the daily pipeline on a schedule. Off by default: the eval set assumes data through 2026-10-31, so backfill once and enable only if you want new synthetic days."
}

variable "pipeline_image" {
  type        = string
  description = "Initial pipeline image; CI updates the job afterwards."
  default     = "us-docker.pkg.dev/cloudrun/container/job"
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

variable "allow_destroy" {
  description = "Teardown switch: lifts table deletion protection and lets datasets/buckets be destroyed with their contents. Apply with true, then terraform destroy -var allow_destroy=true."
  type        = bool
  default     = false
}
