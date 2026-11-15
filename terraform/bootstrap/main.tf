# One-time bootstrap: the versioned GCS bucket that holds Terraform state for ../
#   cd terraform/bootstrap && terraform init && terraform apply -var project_id=YOUR_PROJECT
terraform {
  required_version = ">= 1.6"
  required_providers {
    google = { source = "hashicorp/google", version = "~> 6.0" }
  }
}

variable "project_id" { type = string }
variable "region" {
  type    = string
  default = "us-central1"
}

provider "google" {
  project = var.project_id
  region  = var.region
}

resource "google_storage_bucket" "tf_state" {
  name                        = "${var.project_id}-callsignal-tfstate"
  location                    = "US"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  versioning { enabled = true }
  lifecycle_rule {
    condition { num_newer_versions = 20 }
    action { type = "Delete" }
  }
}

output "state_bucket" { value = google_storage_bucket.tf_state.name }
