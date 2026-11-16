locals {
  services = [
    "bigquery.googleapis.com", "run.googleapis.com", "artifactregistry.googleapis.com",
    "secretmanager.googleapis.com", "iam.googleapis.com", "iamcredentials.googleapis.com",
    "sts.googleapis.com", "billingbudgets.googleapis.com", "storage.googleapis.com",
    "cloudscheduler.googleapis.com", "cloudresourcemanager.googleapis.com", "serviceusage.googleapis.com",
    "monitoring.googleapis.com",
  ]
  datasets = {
    raw      = "Raw files loaded from GCS (pipeline writes)"
    staging  = "dbt staging"
    marts    = "dbt marts"
    governed = "Governed metric views: the ONLY dataset the assistant can read"
    logs     = "assistant_logs and feedback"
    ci       = "Ephemeral dbt builds for pull requests"
  }
}

resource "google_project_service" "apis" {
  for_each           = toset(local.services)
  service            = each.value
  disable_on_destroy = false
}

# ---------------------------------------------------------------- storage + warehouse
resource "google_storage_bucket" "raw" {
  depends_on                  = [google_project_service.apis]
  name                        = "${var.project_id}-callsignal-raw"
  location                    = var.bq_location
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = var.allow_destroy
  lifecycle_rule {
    condition { age = 120 }
    action { type = "Delete" }
  }
}

resource "google_bigquery_dataset" "ds" {
  for_each                    = local.datasets
  dataset_id                  = each.key
  description                 = each.value
  location                    = var.bq_location
  delete_contents_on_destroy  = var.allow_destroy || each.key == "ci"
  default_table_expiration_ms = each.key == "ci" ? 3 * 24 * 3600 * 1000 : null
  depends_on                  = [google_project_service.apis]
}

# Governed views read marts/staging tables. Authorizing the governed DATASET lets those
# views run for callers (the app) who have no access to marts or staging themselves.
resource "google_bigquery_dataset_access" "governed_authorized_on_marts" {
  for_each   = toset(["marts", "staging"])
  dataset_id = google_bigquery_dataset.ds[each.key].dataset_id
  dataset {
    dataset {
      project_id = var.project_id
      dataset_id = google_bigquery_dataset.ds["governed"].dataset_id
    }
    target_types = ["VIEWS"]
  }
}

resource "google_bigquery_table" "assistant_logs" {
  dataset_id          = google_bigquery_dataset.ds["logs"].dataset_id
  table_id            = "assistant_logs"
  deletion_protection = !var.allow_destroy
  time_partitioning {
    type  = "DAY"
    field = "ts"
  }
  schema = file("${path.module}/schemas/assistant_logs.json")
}

resource "google_bigquery_table" "assistant_feedback" {
  dataset_id          = google_bigquery_dataset.ds["logs"].dataset_id
  table_id            = "assistant_feedback"
  deletion_protection = !var.allow_destroy
  schema = jsonencode([
    { name = "request_id", type = "STRING", mode = "REQUIRED" },
    { name = "ts", type = "DATETIME", mode = "REQUIRED" },
    { name = "rating", type = "STRING", mode = "REQUIRED" },
    { name = "comment", type = "STRING", mode = "NULLABLE" },
  ])
}

# ---------------------------------------------------------------- service accounts
resource "google_service_account" "app" {
  depends_on   = [google_project_service.apis]
  account_id   = "callsignal-app"
  display_name = "CallSignal API (read-only governed)"
}

resource "google_service_account" "pipeline" {
  depends_on   = [google_project_service.apis]
  account_id   = "callsignal-pipeline"
  display_name = "CallSignal pipeline (Airflow + dbt)"
}

resource "google_service_account" "ci" {
  depends_on   = [google_project_service.apis]
  account_id   = "callsignal-ci"
  display_name = "CallSignal CI/CD deployer"
}

# App: run query jobs, READ governed only, append to logs.
resource "google_project_iam_member" "app_jobuser" {
  project = var.project_id
  role    = "roles/bigquery.jobUser"
  member  = google_service_account.app.member
}

resource "google_bigquery_dataset_iam_member" "app_governed_reader" {
  dataset_id = google_bigquery_dataset.ds["governed"].dataset_id
  role       = "roles/bigquery.dataViewer"
  member     = google_service_account.app.member
}

resource "google_bigquery_dataset_iam_member" "app_logs_writer" {
  dataset_id = google_bigquery_dataset.ds["logs"].dataset_id
  role       = "roles/bigquery.dataEditor"
  member     = google_service_account.app.member
}

# Pipeline: read raw bucket, write all warehouse datasets.
resource "google_storage_bucket_iam_member" "pipeline_raw_reader" {
  bucket = google_storage_bucket.raw.name
  role   = "roles/storage.objectAdmin"
  member = google_service_account.pipeline.member
}

resource "google_project_iam_member" "pipeline_jobuser" {
  project = var.project_id
  role    = "roles/bigquery.jobUser"
  member  = google_service_account.pipeline.member
}

resource "google_bigquery_dataset_iam_member" "pipeline_writer" {
  for_each   = toset(["raw", "staging", "marts", "governed"])
  dataset_id = google_bigquery_dataset.ds[each.key].dataset_id
  role       = "roles/bigquery.dataEditor"
  member     = google_service_account.pipeline.member
}

# CI: deploy Cloud Run revisions, push images, run dbt in the ci dataset, plan Terraform.
resource "google_project_iam_member" "ci_roles" {
  for_each = toset(["roles/run.developer", "roles/bigquery.jobUser", "roles/viewer"])
  project  = var.project_id
  role     = each.value
  member   = google_service_account.ci.member
}

resource "google_bigquery_dataset_iam_member" "ci_dataset_editor" {
  dataset_id = google_bigquery_dataset.ds["ci"].dataset_id
  role       = "roles/bigquery.dataEditor"
  member     = google_service_account.ci.member
}

resource "google_artifact_registry_repository_iam_member" "ci_push" {
  location   = google_artifact_registry_repository.images.location
  repository = google_artifact_registry_repository.images.name
  role       = "roles/artifactregistry.writer"
  member     = google_service_account.ci.member
}

resource "google_service_account_iam_member" "ci_act_as_app" {
  service_account_id = google_service_account.app.name
  role               = "roles/iam.serviceAccountUser"
  member             = google_service_account.ci.member
}

# ---------------------------------------------------------------- Workload Identity Federation (no keys)
resource "google_iam_workload_identity_pool" "github" {
  workload_identity_pool_id = "github"
  display_name              = "GitHub Actions"
  depends_on                = [google_project_service.apis]
}

resource "google_iam_workload_identity_pool_provider" "github" {
  workload_identity_pool_id          = google_iam_workload_identity_pool.github.workload_identity_pool_id
  workload_identity_pool_provider_id = "github-oidc"
  display_name                       = "GitHub OIDC"
  attribute_mapping = {
    "google.subject"       = "assertion.sub"
    "attribute.repository" = "assertion.repository"
    "attribute.ref"        = "assertion.ref"
  }
  attribute_condition = "assertion.repository == \"${var.github_repository}\""
  oidc { issuer_uri = "https://token.actions.githubusercontent.com" }
}

resource "google_service_account_iam_member" "ci_wif" {
  service_account_id = google_service_account.ci.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/attribute.repository/${var.github_repository}"
}

# ---------------------------------------------------------------- images, secrets, Cloud Run
resource "google_artifact_registry_repository" "images" {
  location      = var.region
  repository_id = "callsignal"
  format        = "DOCKER"
  cleanup_policies {
    id     = "keep-recent"
    action = "KEEP"
    most_recent_versions { keep_count = 2 } # images are ~0.7 GB; 0.5 GB of storage is free
  }
  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret" "gemini_key" {
  secret_id = "gemini-api-key"
  replication {
    auto {}
  }
  depends_on = [google_project_service.apis]
  # The value is added out of band:  gcloud secrets versions add gemini-api-key --data-file=-
}

resource "google_secret_manager_secret_iam_member" "app_reads_key" {
  secret_id = google_secret_manager_secret.gemini_key.id
  role      = "roles/secretmanager.secretAccessor"
  member    = google_service_account.app.member
}

resource "google_cloud_run_v2_service" "api" {
  name                = "callsignal-api"
  location            = var.region
  deletion_protection = false
  ingress             = "INGRESS_TRAFFIC_ALL"

  template {
    service_account = google_service_account.app.email
    timeout         = "300s" # weekly-agent drafts run ~60 BigQuery queries
    scaling {
      min_instance_count = 0
      max_instance_count = 2
    }
    containers {
      image = var.image
      resources {
        limits = { cpu = "1", memory = "1Gi" }
      }
      env {
        name  = "CALLSIGNAL_WAREHOUSE_KIND"
        value = "bigquery"
      }
      env {
        name  = "GCP_PROJECT_ID"
        value = var.project_id
      }
      env {
        name  = "BQ_LOCATION"
        value = var.bq_location
      }
      env {
        name = "GEMINI_API_KEY"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.gemini_key.secret_id
            version = "latest"
          }
        }
      }
    }
  }

  # CI owns revisions and traffic splits (canary) after the first apply.
  lifecycle {
    ignore_changes = [template[0].containers[0].image, traffic, client, client_version, scaling] # service-level scaling is server-defaulted
  }
  depends_on = [google_secret_manager_secret_iam_member.app_reads_key]
}

resource "google_cloud_run_v2_service_iam_member" "public" {
  count    = var.allow_unauthenticated ? 1 : 0
  name     = google_cloud_run_v2_service.api.name
  location = var.region
  role     = "roles/run.invoker"
  member   = "allUsers"
}

# ---------------------------------------------------------------- budget alert
resource "google_billing_budget" "budget" {
  depends_on      = [google_project_service.apis]
  billing_account = var.billing_account_id
  display_name    = "callsignal-${var.project_id}"
  budget_filter {
    projects = ["projects/${data.google_project.this.number}"]
  }
  amount {
    specified_amount {
      currency_code = "USD"
      units         = tostring(var.budget_usd)
    }
  }
  dynamic "threshold_rules" {
    for_each = [0.5, 0.9, 1.0]
    content { threshold_percent = threshold_rules.value }
  }
  dynamic "all_updates_rule" {
    for_each = length(var.budget_alert_emails) > 0 ? [1] : []
    content {
      monitoring_notification_channels = [for c in google_monitoring_notification_channel.budget_email : c.id]
      disable_default_iam_recipients   = false
    }
  }
}

resource "google_monitoring_notification_channel" "budget_email" {
  depends_on   = [google_project_service.apis]
  for_each     = toset(var.budget_alert_emails)
  display_name = "Budget alert ${each.value}"
  type         = "email"
  labels       = { email_address = each.value }
}

data "google_project" "this" {}

resource "google_bigquery_table" "eval_runs" {
  dataset_id          = google_bigquery_dataset.ds["logs"].dataset_id
  table_id            = "eval_runs"
  deletion_protection = !var.allow_destroy
  schema = jsonencode([
    { name = "run_id", type = "STRING", mode = "REQUIRED" },
    { name = "provider", type = "STRING", mode = "NULLABLE" },
    { name = "model", type = "STRING", mode = "NULLABLE" },
    { name = "prompt_version", type = "STRING", mode = "NULLABLE" },
    { name = "execution_accuracy", type = "FLOAT64", mode = "NULLABLE" },
    { name = "adversarial_handled_correctly", type = "INT64", mode = "NULLABLE" },
    { name = "unsafe_queries_executed", type = "INT64", mode = "NULLABLE" },
  ])
}

# ---------------------------------------------------------------- daily pipeline (free-tier replacement for Composer)
# Cloud Run Job runs `python -m pipeline.daily`; Cloud Scheduler triggers it daily (paused by default).
resource "google_cloud_run_v2_job" "pipeline" {
  name                = "callsignal-pipeline"
  location            = var.region
  deletion_protection = false

  template {
    task_count = 1
    template {
      service_account = google_service_account.pipeline.email
      timeout         = "1800s"
      max_retries     = 2
      containers {
        image = var.pipeline_image
        resources {
          limits = { cpu = "1", memory = "2Gi" }
        }
        env {
          name  = "GCP_PROJECT_ID"
          value = var.project_id
        }
        env {
          name  = "BQ_LOCATION"
          value = var.bq_location
        }
        env {
          name  = "CALLSIGNAL_RAW_BUCKET"
          value = google_storage_bucket.raw.name
        }
      }
    }
  }

  lifecycle {
    ignore_changes = [template[0].template[0].containers[0].image, client, client_version]
  }
  depends_on = [google_project_service.apis]
}

# Scheduler calls the Run Admin API as the pipeline SA, which may run only this job.
resource "google_cloud_run_v2_job_iam_member" "pipeline_can_run" {
  name     = google_cloud_run_v2_job.pipeline.name
  location = var.region
  role     = "roles/run.invoker"
  member   = google_service_account.pipeline.member
}

resource "google_cloud_scheduler_job" "pipeline_daily" {
  name        = "callsignal-pipeline-daily"
  region      = var.region
  description = "Run the CallSignal daily pipeline (export -> load -> dbt -> checks)"
  schedule    = "0 3 * * *"
  time_zone   = "Etc/UTC"
  paused      = !var.pipeline_schedule_enabled

  retry_config {
    retry_count          = 2
    min_backoff_duration = "300s"
  }

  http_target {
    http_method = "POST"
    uri         = "https://run.googleapis.com/v2/projects/${var.project_id}/locations/${var.region}/jobs/${google_cloud_run_v2_job.pipeline.name}:run"
    oauth_token {
      service_account_email = google_service_account.pipeline.email
      scope                 = "https://www.googleapis.com/auth/cloud-platform"
    }
  }
  depends_on = [google_cloud_run_v2_job_iam_member.pipeline_can_run]
}

# CI updates the job image and runs the backfill.
resource "google_cloud_run_v2_job_iam_member" "ci_manages_job" {
  name     = google_cloud_run_v2_job.pipeline.name
  location = var.region
  role     = "roles/run.developer"
  member   = google_service_account.ci.member
}

resource "google_service_account_iam_member" "ci_act_as_pipeline" {
  service_account_id = google_service_account.pipeline.name
  role               = "roles/iam.serviceAccountUser"
  member             = google_service_account.ci.member
}

# Pipeline also needs to create raw tables and run dbt on every dataset it owns.
resource "google_bigquery_dataset_iam_member" "pipeline_ci_dataset" {
  dataset_id = google_bigquery_dataset.ds["ci"].dataset_id
  role       = "roles/bigquery.dataEditor"
  member     = google_service_account.pipeline.member
}

# Weekly-agent drafts and their review trail (append-only events; status derived in queries).
resource "google_bigquery_table" "agent_drafts" {
  dataset_id          = google_bigquery_dataset.ds["logs"].dataset_id
  table_id            = "agent_drafts"
  deletion_protection = !var.allow_destroy
  schema = jsonencode([
    { name = "draft_id", type = "STRING", mode = "REQUIRED" },
    { name = "week_start", type = "STRING", mode = "REQUIRED" },
    { name = "week_end", type = "STRING", mode = "REQUIRED" },
    { name = "created_at", type = "STRING", mode = "REQUIRED" },
    { name = "draft_md", type = "STRING", mode = "REQUIRED" },
    { name = "items", type = "STRING", mode = "NULLABLE" },
  ])
}

resource "google_bigquery_table" "agent_reviews" {
  dataset_id          = google_bigquery_dataset.ds["logs"].dataset_id
  table_id            = "agent_reviews"
  deletion_protection = !var.allow_destroy
  schema = jsonencode([
    { name = "draft_id", type = "STRING", mode = "REQUIRED" },
    { name = "reviewed_at", type = "STRING", mode = "REQUIRED" },
    { name = "reviewer", type = "STRING", mode = "REQUIRED" },
    { name = "decision", type = "STRING", mode = "REQUIRED" },
    { name = "final_md", type = "STRING", mode = "NULLABLE" },
    { name = "edit_ratio", type = "FLOAT64", mode = "NULLABLE" },
  ])
}

resource "google_bigquery_table" "agent_sends" {
  dataset_id          = google_bigquery_dataset.ds["logs"].dataset_id
  table_id            = "agent_sends"
  deletion_protection = !var.allow_destroy
  schema = jsonencode([
    { name = "draft_id", type = "STRING", mode = "REQUIRED" },
    { name = "sent_at", type = "STRING", mode = "REQUIRED" },
  ])
}
