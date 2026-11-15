output "api_url" { value = google_cloud_run_v2_service.api.uri }
output "artifact_registry" { value = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.images.repository_id}" }
output "raw_bucket" { value = google_storage_bucket.raw.name }
output "workload_identity_provider" { value = google_iam_workload_identity_pool_provider.github.name }
output "ci_service_account" { value = google_service_account.ci.email }
output "app_service_account" { value = google_service_account.app.email }
output "pipeline_service_account" { value = google_service_account.pipeline.email }
output "pipeline_job" { value = google_cloud_run_v2_job.pipeline.name }
