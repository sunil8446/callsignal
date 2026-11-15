# CallSignal runbook

Who this is for: the 2–3 people operating CallSignal. Every alert below names the signal,
where to look, and what to do, in order.

## Dashboards and signals

| Signal | Source | Normal | Page / act when |
|---|---|---|---|
| Golden-set execution accuracy | `logs.v_eval_accuracy` (CI on every prompt/catalog PR) | ≥ baseline in `evals/baseline.json` | drops more than 2 points, or any unsafe query executed |
| Data freshness | `governed.gov_data_freshness`, Airflow `governed_freshness_check` | complete through yesterday by 06:00 | not updated by 07:00 |
| p95 latency | `logs.v_daily_latency` | < 5 s | > 10 s for an hour |
| Rejection mix | `logs.v_rejections` | mostly `(none)` | `table_not_allowed` / `forbidden_*` spike, or `bytes_cap` > 5% |
| Cost | `logs.v_cost`, GCP budget alert ($5) | well under budget | 50% / 90% / 100% budget emails |
| Question-mix drift | `logs.v_question_drift` | weekly PSI < 0.1 | PSI > 0.2 two weeks running |

## Accuracy dropped

1. Open the failing eval report (CI artifact `eval-report`, or `evals/reports/latest.md`). Look at *which* questions regressed and their difficulty.
2. Diff what changed since the last passing run: `app/prompt.py`, `app/examples.yml`, `metrics.yml`, `dbt/models/governed/`, model version (`GEMINI_MODEL`).
3. If the **model** changed (provider-side update or our `GEMINI_MODEL` bump): pin the previous model, redeploy, then compare both with `uv run python -m evals.run_eval --provider gemini --model <m>` for each.
4. If a **governed view or metric definition** changed: re-run the reference SQL (`uv run pytest tests/test_golden.py`). A view change that alters golden answers needs the golden set updated in the same PR, with a note why.
5. If the **prompt** changed: revert the prompt PR; the gate should have caught it, so check why it passed (missing `GEMINI_API_KEY` secret makes the gate skip with a warning).
6. Never "fix" accuracy by editing expected results to match model output.

## Data is stale

1. Airflow UI → `callsignal_daily` → the failed task.
   - `wait_for_files.*` timed out: the upstream export did not land. Check `gs://<project>-callsignal-raw/raw/<table>/dt=<ds>/`. Escalate to the export owner; nothing to rerun yet.
   - `load_raw.*` failed: usually a schema change in the export. Compare the CSV header with `COLUMNS` in the DAG.
   - `raw_volume_check` failed: partial file. Re-trigger the export for that date, then clear the DAG run. Loads use `WRITE_TRUNCATE` on the day partition, so reruns are safe.
   - `dbt_build` failed: read the dbt test that failed. Reconciliation failures (`reconcile_*`) mean counts disagree between grains: do not hand-patch tables; find the bad partition and reload it.
2. While stale, answers still show the true `data_complete_through` date, so users see it. Post in the ops channel if > 1 day.
3. Backfill a range: `airflow dags backfill callsignal_daily -s <start> -e <end>` (idempotent per partition).

## Costs spiked

1. `logs.v_cost` → is it LLM tokens or BigQuery bytes?
2. **Tokens**: a prompt change that grew the context (catalog/examples), or a retry loop. Check `prompt_tokens` median by `prompt_version`.
3. **Bytes**: look for `bytes_scanned` outliers in `assistant_logs`. The dry-run cap (`CALLSIGNAL_BYTES_CAP`, default 200 MB) and `maximum_bytes_billed` bound any single query; a spike means many queries. Check per-user volume; lower `CALLSIGNAL_RATE_LIMIT_PER_MIN` if one user is looping.
4. If the budget hits 100%: scale Cloud Run to zero (`gcloud run services update callsignal-api --max-instances 0`) and investigate before restoring.

## Guardrail rejections spiked

1. `logs.v_rejections` by `rejection_code`. Pull examples: `SELECT question, generated_sql FROM logs.assistant_logs WHERE rejection_code = '<code>' ORDER BY ts DESC LIMIT 20`.
2. `missing_date_filter` / `table_not_allowed` on ordinary questions → the model is drifting from the prompt; treat like an accuracy drop.
3. `forbidden_*` / `not_select` clustered on one user → likely probing. The guardrail held (nothing executed); review and rate-limit or block that user.

## Bad deploy

The deploy workflow sends 10% of traffic to a canary and runs `scripts/smoke.sh`; on failure it moves 100% back to the previous revision automatically. Manual rollback:

```bash
gcloud run revisions list --service callsignal-api --region us-central1
gcloud run services update-traffic callsignal-api --region us-central1 --to-revisions <previous-revision>=100
```

## First-time setup (GCP)

1. `cd terraform/bootstrap && terraform init && terraform apply -var project_id=<project>` (state bucket).
2. `cd terraform && terraform init -backend-config="bucket=<project>-callsignal-tfstate"` then `terraform apply` with `terraform.tfvars` (see `terraform.tfvars.example`).
3. Add the Gemini key to Secret Manager: `gcloud secrets versions add gemini-api-key --data-file=-`.
4. GitHub repo → Settings → Variables: `GCP_PROJECT_ID`, `GCP_REGION`, `GCP_BILLING_ACCOUNT`, `WIF_PROVIDER` and `CI_SERVICE_ACCOUNT` (from `terraform output`). Secret: `GEMINI_API_KEY` (for the PR eval gate).
5. Apply `monitoring/bigquery_views.sql` (replace `PROJECT`) and point Looker Studio at the `logs.v_*` views.
6. Upload this repo to the Composer DAGs bucket under `callsignal/` and set Airflow Variables `callsignal_project`, `callsignal_raw_bucket`.
