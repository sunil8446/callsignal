# Building the CallSignal monitoring dashboard in Looker Studio

About 10 minutes. Everything reads the `logs.v_*` views in BigQuery project
`callsignal-261115-sc` (created from `monitoring/bigquery_views.sql`). Looker Studio is free.

## 1. Create the report and connect the first view

1. Open https://lookerstudio.google.com signed in as the account that owns the GCP project.
2. **Create → Report**. If asked, accept the Looker Studio terms (your decision).
3. In **Add data to report**, pick **BigQuery** → **My Projects** → `callsignal-261115-sc` → dataset `logs` → table `v_daily_latency` → **Add** → **Add to report**.
4. Rename the report (top left) to **CallSignal monitoring**.

## 2. Add the other views as data sources

**Resource → Manage added data sources → Add a data source → BigQuery** and add, one at a time from the same project and dataset:
`v_rejections`, `v_cost`, `v_feedback`, `v_question_drift`, `v_eval_accuracy`.

## 3. Charts (Insert menu; set the data source in the right-hand panel)

| Chart | Data source | Dimension | Metric(s) |
|---|---|---|---|
| Scorecard ×2 | `v_daily_latency` | — | `requests` (Sum), `answered` (Sum) |
| Time series: latency | `v_daily_latency` | `day` | `p50_ms`, `p95_ms` (Max) |
| Bar: guardrail rejections | `v_rejections` | `rejection_code` | `requests` (Sum) |
| Table: tokens and cost | `v_cost` | `day`, `model` | `median_prompt_tokens`, `median_output_tokens` |
| Pie: feedback | `v_feedback` | `rating` | `n` (Sum) |
| Table: question-mix drift | `v_question_drift` | `week`, `qtype` | `cur` (share), `psi_week` |
| Table: eval accuracy over time | `v_eval_accuracy` | `run_at`, `model`, `prompt_version` | `execution_accuracy`, `adversarial_handled_correctly`, `unsafe_queries_executed` |

Tip: for `psi_week`, add a conditional format (Style tab): red when > 0.2 (significant shift in what people ask).

## 4. Keep it private

Leave sharing as is (only you). To show it in an interview, use **View** mode or **File → Download → PDF**.

## Notes

- `v_cost` has a placeholder price table inside the view; dollar cost per question is computed in
  `evals/` from `evals/pricing.yml` (≈ $0.0016 per question for gemini-3.5-flash-lite).
- Drift (`psi_week`) needs at least two weeks of traffic; with one week it shows a single row.
