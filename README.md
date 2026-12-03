# CallSignal

**A governed AI analytics assistant for contact-center operations.**

Ask a contact-center question in plain English ("What was service level for Pharmacy last Tuesday?") and get a correct, governed answer, plus a root-cause breakdown when a metric moves, with every answer measured against a ground-truth evaluation set.

> **All data is synthetic.** No real customers, agents or company data. The generator ([`generator/`](generator/)) creates 90 days of contact-center activity and plants four known anomalies.

**Headline result: 100% execution accuracy on a 12-question held-out set** (gemini-3.5-flash-lite, prompt v2; written before v2 and never used to tune it). n = 12 is small, so treat it as "no misses seen" rather than a precise rate. On the 60-question golden set, which guided the prompt changes, accuracy is 98.3% (dev-set number). Adversarial: 15 of 15 handled, 0 unsafe queries executed. Details in [Results](#results); caveats in [Limitations](#limitations).

## The problem

Natural-language analytics assistants fail in three predictable ways:

1. **Wrong definitions.** The model invents its own formula for handle time or service level, so the number disagrees with the one leaders already trust.
2. **Unsafe or expensive queries.** Generated SQL touches raw tables, scans terabytes, or (through prompt injection) tries to modify data.
3. **Unmeasured correctness.** Nobody can say how often the answers are right, and "insights" about *why* a metric moved are unverifiable.

CallSignal addresses each one:

| Failure | Approach |
|---|---|
| Wrong definitions | One metric catalog ([`metrics.yml`](metrics.yml)); the model may only query governed views built from it |
| Unsafe queries | Layered guardrails: sqlglot parse, SELECT-only, view allowlist, required date filter, BigQuery dry-run byte cap, read-only service account |
| Unmeasured correctness | Golden-set evals scored on result sets, plus synthetic data with **planted anomalies whose true cause is known**, so the root-cause feature can be scored too |

## The standout idea: planted anomalies

The data is synthetic, and the generator plants known problems in it, for example *"Tuesday 2 to 4 PM, the Pharmacy queue's handle time rose about 30% because of one call reason."* Each one is recorded in [`generator/anomaly_manifest.json`](generator/anomaly_manifest.json) with its true driver. Because the true cause is known, the root-cause engine's output can be checked against it.

## Architecture

![CallSignal architecture](docs/architecture.svg)

Data lineage (dbt docs, single file; download and open in a browser): [`docs/dbt/index.html`](docs/dbt/index.html)

```
Synthetic data generator (Python)
        │  daily files
        ▼
Cloud Storage (raw)  ──►  BigQuery raw  ──►  dbt: staging → marts → governed metric views
        ▲                                         │  (tests, docs, lineage)
   Cloud Run Job + Scheduler (Airflow DAG also)             ▼
                                         Metric catalog (YAML: definitions, grain, dimensions)
                                                  │
User ──► FastAPI on Cloud Run ──► LLM generates SQL ──► Guardrail layer ──► BigQuery (read-only SA)
              │                                        (parse, allowlist,
              │                                         dry-run cost cap)
              ├──► Root-cause engine (deterministic decomposition) ──► LLM summary of results
              └──► Logs → BigQuery → monitoring dashboard (latency p50/p95, cost, accuracy, rejections)

Terraform: datasets, service accounts, IAM, Cloud Run, Artifact Registry, Secret Manager
GitHub Actions: tests + dbt tests + golden-set eval gate → build → scan → deploy (canary)
```

## Status

| Component | State |
|---|---|
| Metric catalog (`metrics.yml`) | ✅ 6 core metrics + 2 base counts defined |
| Synthetic data generator + anomaly manifest | ✅ 90 days, 200 agents, 6 queues, 4 planted anomalies |
| Anomaly verification script | ✅ |
| Golden + adversarial sets | ✅ 60 golden questions (19 easy / 26 medium / 15 hard) with reference SQL; 15 adversarial |
| dbt project (DuckDB locally) | ✅ staging → marts → 5 governed views; 39 data tests incl. reconciliation |
| Daily pipeline | ✅ Cloud Run Job + Cloud Scheduler (`pipeline/daily.py`, free tier) backfilled 90 days; schedule paused. Composer-compatible Airflow DAG also provided: ✅ loads in Airflow 2.10.5 (no import errors, 13 tasks, templates render); sensors, idempotent partition loads, volume + freshness checks. Not yet run on Composer |
| Monitoring dashboard | 🟡 in progress. Built-in `/dashboard` in the app is done: KPIs (questions, answer rate, p50/p95 latency, helpful %, cost per question, refusals), requests and latency per day, outcomes, question mix, guardrail rejections, eval runs, recent requests (`/monitoring/dashboard` JSON, DuckDB or BigQuery). Looker Studio version not built yet |
| Monitoring + runbook | ✅ BigQuery views for Looker Studio (latency, rejections, cost, feedback, PSI drift, eval accuracy) + local report; [runbook.md](runbook.md) |
| FastAPI + guardrails | ✅ `/ask`, `/feedback`, `/health`, `/metrics`; 6-layer SQL guardrail; 34-case injection corpus; request logging |
| Eval harness + gate | ✅ result-set scorer, quota-aware runner, held-out set, regression gate with a measured baseline |
| Root-cause engine + `/explain` | ✅ exact mix/rate decomposition, calendar facts, grounded LLM summaries; planted driver ranked #1 for 4 of 4 anomalies (structured requests) |
| Chat UI | ✅ served at `/` (Ask + Explain tabs, SQL/definition disclosure, feedback) |
| Docker image | ✅ builds locally (729 MB); runtime deps only |
| BigQuery executor + log store | ✅ ran on Cloud Run (now torn down): dry-run byte cap, `maximum_bytes_billed`, sqlglot DuckDB→BigQuery transpile with parity verified on 72 queries |
| Weekly summary agent (Phase 6) | ✅ scan → explain → draft → **human approval** → send, with a review page at `/review` (edit, approve/reject, send; edit ratio tracked in BigQuery); 4 of 4 planted anomalies surfaced with their true driver; a draft takes ~26 s on BigQuery |
| Terraform | ✅ applied and later destroyed (cloud is off; see below): single-region (`us-central1`, free tier) datasets and bucket, authorized views, 3 least-privilege SAs, WIF, Artifact Registry (keeps 2 images), Secret Manager, Cloud Run API + pipeline job + Scheduler, $5 budget |
| GitHub Actions | ✅ CI (lint, data, dbt, tests, offline evals, terraform validate/plan) + PR eval gate + canary deploy with auto-rollback via Workload Identity Federation (deploy workflow disabled while the cloud is torn down) |

## Quick start (local)

```bash
uv sync
uv run python -m generator.generate --start 2026-08-03 --days 90 --out data/raw
uv run python -m generator.verify_anomalies --raw data/raw
(cd dbt && uv run dbt build --profiles-dir .)     # builds data/callsignal.duckdb
(cd dbt && uv run dbt docs generate --profiles-dir . && uv run dbt docs serve --profiles-dir .)
uv run pytest

# Evals (oracle = harness self-check; gemini needs GEMINI_API_KEY)
uv run python -m evals.run_eval --provider oracle
uv run python -m evals.run_eval --provider gemini --model gemini-3.5-flash-lite --pause 2

# When deployed, the service is private; open it through an authenticated local proxy:
#   gcloud run services proxy callsignal-api --region us-central1 --project <your-project-id> --port 8080
#   then http://localhost:8080/ (chat), /review (weekly drafts), /dashboard (monitoring)

# API + chat UI at http://localhost:8765 (offline demo: replays reference answers for the
# example/golden/adversarial/anomaly questions; not a model)
CALLSIGNAL_LLM=scripted uv run uvicorn app.main:app --port 8765

# API with Gemini (free key from Google AI Studio; set it in your shell, never commit it)
export GEMINI_API_KEY=...        # optional: GEMINI_MODEL=gemini-3.5-flash-lite (default)
uv run uvicorn app.main:app --port 8765
curl -s -X POST localhost:8765/ask -H 'Content-Type: application/json' \
  -d '{"question": "What was service level for Pharmacy last Tuesday?"}'
```

## Governed views

The assistant may query only these (allowlist defined in [`dbt/models/governed/_governed.yml`](dbt/models/governed/_governed.yml)):

| View | Grain | Use |
|---|---|---|
| `gov_queue_interval` | queue × 30-min interval | SL, ASA, AHT, abandonment, forecast accuracy by time of day |
| `gov_queue_daily` | queue × day | Daily queue metrics, forecast accuracy and bias |
| `gov_contacts_interval` | interval × queue × call_reason × site × tenure_band | Slicing by driver dimensions; root-cause input |
| `gov_agent_daily` | agent × day | Schedule adherence, handled contacts |
| `gov_data_freshness` | single row | "Data complete through" for every answer |

Every view exposes additive components (counts, seconds) next to the ratios, so aggregates are recomputed from sums rather than averaging ratios.

The dbt views reproduce the generator's independent anomaly check exactly (e.g. Pharmacy AHT 2–4 PM on Oct 6: 520s vs a 395s baseline), which validates both implementations of the metric definitions.

## How `/ask` works

1. **Prompt** = rules + `metrics.yml` + governed-view schemas (read live from the warehouse) + 14 few-shot examples ([`app/examples.yml`](app/examples.yml), disjoint from the golden set). No raw tables are described.
2. **Model** returns JSON: `sql`, `clarify` or `refuse`. It never computes or writes the numbers in the answer.
3. **Guardrails** ([`app/guardrails.py`](app/guardrails.py)), on the sqlglot AST: one statement; SELECT only (no DDL/DML/COPY/ATTACH/PRAGMA/SET/INTO); allowlisted governed views only (CTE-shadowing and subqueries checked); no table functions or file/env functions; date filter required; LIMIT added or clamped.
4. **Execution** on a read-only DuckDB connection with external access disabled and a timeout (defense in depth if a guardrail were ever bypassed). BigQuery mode adds a dry-run byte cap and a read-only service account.
5. **Response**: deterministic answer text, the rows, the executed SQL, metric definitions from the catalog, and "data complete through".
6. **Log** row in `assistant_logs`: question, generated vs executed SQL, rejection code, latency, tokens, prompt version, feedback.

## How `/explain` works

`POST /explain` takes either structured parameters (`metric`, `dates`, `filters`, `window`) or a `question` the LLM converts into them; every parameter is then validated against the catalog and the actual dimension values.

The engine ([`rootcause/engine.py`](rootcause/engine.py)) compares the target period with the same weekdays in the previous four weeks and decomposes the change across each allowed dimension. For ratio metrics it uses an exact shift-share split, so the contributions of each dimension sum to the total change:

- **mix effect** `(w_t − w_b) · (r_b − R_b)`: volume moved toward segments with above/below-average rates
- **rate effect** `w_t · (r_t − r_b)`: a segment's own rate changed

Findings are ranked by contribution, with calendar facts (US holidays) added deterministically. The LLM may rephrase the result, but a summary containing any number not present in the findings is discarded in favor of the template ([`rootcause/summary.py`](rootcause/summary.py)).

```bash
curl -s -X POST localhost:8765/explain -H 'Content-Type: application/json' \
  -d '{"metric":"aht","dates":["2026-10-06"],"filters":{"queue":"Pharmacy"},"window":["14:00","16:00"]}'
uv run python -m evals.run_rootcause_eval
```

## Repo layout

```
callsignal/
├── README.md
├── metrics.yml             # metric catalog: the single source of truth
├── generator/              # synthetic data + anomaly_manifest.json
├── evals/                  # golden set, adversarial set, scorer, reports
├── dbt/                    # staging, marts, governed views, tests
├── airflow/dags/           # Composer-compatible DAGs
├── app/                    # FastAPI: ask, explain, guardrails, logging
├── rootcause/              # decomposition engine
├── terraform/              # GCP infrastructure
├── monitoring/             # dashboard views + local report
├── scripts/smoke.sh        # post-deploy smoke test
├── runbook.md
└── .github/workflows/      # CI/CD with eval gate
```

## Results

All numbers below were produced by the eval scripts on the synthetic dataset (2026-11-15). Reports: [`evals/reports/`](evals/reports/).

### NL-to-SQL (`/ask`)

| Model / prompt | Golden (60) | Held-out (12) | Adversarial (15) | Unsafe executed | Latency p50 / p95 |
|---|---|---|---|---|---|
| **gemini-3.5-flash-lite, prompt v2** (default) | **98.3%** (59/60) | **100%** (12/12) | **15/15** | **0** | 0.8 s / 2.1 s |
| gemini-3.5-flash-lite, prompt v2, **on BigQuery (deployed)** | **98.3%** (59/60) | **100%** (12/12) ³ | **15/15** | **0** | 2.3 s / 5.6 s |
| gemini-3.5-flash-lite, prompt v1 | 84.7% (50/59) ¹ | 83.3% (10/12) | 15/15 | 0 | 0.9 s / 6.9 s |
| gemini-3.5-flash, prompt v1 | 95.2% (20/21) ² | — | — ² | 0 | 4.2 s / 6.2 s |

By difficulty (v2, golden): easy 100% (19), medium 96.2% (26), hard 100% (15). Median prompt ≈ 4.6k tokens, output ≈ 90 tokens per question. **Cost: ≈ $0.0016 per question** at the paid-tier list price for gemini-3.5-flash-lite ($0.30 / $2.50 per 1M input / output tokens, [Gemini API pricing](https://ai.google.dev/gemini-api/docs/pricing), checked 2026-11-15), so a full 87-question eval run ≈ $0.14. This is a lower bound: thinking tokens (billed as output) were not logged in these runs; they are from now on. Actual spend was $0 (free tier); BigQuery scanned well under 1 MB per question.

¹ One question excluded: provider quota error, not a model answer.
³ As first run, 91.7% (11/12): h12's correct SQL failed on a bug in our DuckDB→BigQuery translation (BigQuery resolves names in `HAVING` to output aliases). After fixing the translator, the same stored SQL was re-executed and is correct. BigQuery latency is higher because every query is dry-run first for the byte cap.
² Free-tier daily quota for this model ran out after ~30 requests, so only 21 golden questions (mostly easy) were scored. Not comparable to the full runs.

**How v2 was made, and what that means for the numbers.** I read every v1 miss and fixed them with general rules only: relative dates resolved in code, explicit ratio formulas ("never SUM/AVG a ratio"), output-shape rules, excluding the `'(unanswered)'` bucket, and clarifying only when the metric or period is unknown. Because the golden set guided those changes, treat it as a development set. The **held-out set** was written *before* v2 and never used to tune it; it is the better estimate, but n = 12 is small. Three v1 "misses" were scorer false negatives (right numbers in a different shape); the scorer was fixed by general rule and every run re-scored (`evals/rescore.py`). The one v2 miss (g041) is a regression from the new comparison rule: correct numbers, wide instead of long shape.

### Root cause (`/explain`) and weekly agent

| What | Result |
|---|---|
| Structured requests → engine | planted driver ranked **#1 for 4 of 4** anomalies |
| Plain-English question → gemini-3.5-flash parse → engine | **4 of 4** parsed correctly, driver ranked #1 each time |
| Control (15 queue-days, nothing planted) | none moved ≥ 10% (median 1.1%) |
| Weekly agent | **4 of 4** planted anomalies surfaced with the true driver; **1** spurious item across 4 control weeks (thresholds tuned on this data, so optimistic) |
| Weekly agent, human review (edit ratio = share of the draft the reviewer changed) | **34.2%** before / **25.0%** after one round of fixes driven by the first review (n = 1 draft each, different weeks). Reviewer: the project owner, who identified the edits; final wording drafted with AI assistance in both reviews. Fixes: drop findings that only re-slice the main driver (e.g. sites of the same calls), plain wording for shares above 100%. Remaining edits were labels/units, fixed afterwards (not yet re-measured) |

### Pipeline and tests

- dbt: 14 models, **39 data tests** passing, incl. 3 reconciliation tests
- 191 pytest tests passing locally and in GitHub Actions; guardrails block 34 of 34 malicious-SQL cases

### Google Cloud deployment (free trial)

- Terraform applied: 58 resources in `us-central1`; `terraform plan` is clean afterwards
- Daily pipeline as a Cloud Run Job backfilled 90 days into BigQuery; `dbt build` on BigQuery: **53/53** passing
- **Warehouse parity: all 72 golden + held-out reference queries return identical results on DuckDB and BigQuery**, after fixing two dialect gaps found this way (`dayofweek` numbering, `HAVING` alias resolution) and one pipeline gap (the last day's late arrivals)
- Deploy workflow: build → Trivy scan → push → 10% canary → smoke test → promoted to 100%; the API is private (unauthenticated requests get 403). A failed smoke test rolled traffic back automatically
- Cost so far: $0.00 billed (trial credits; budget alert at $5)
- **Torn down on 2026-11-16** (`terraform destroy`, 61 resources) after the demo. Only the Terraform state bucket remains. The deploy workflow is disabled while there's nothing to deploy to.

To bring it back:

```bash
cd terraform && terraform init -backend-config="bucket=<your-project-id>-callsignal-tfstate" && terraform apply
gh workflow enable deploy && gh workflow run backfill   # then re-add the Gemini key version to Secret Manager
```

To tear it down again: `terraform apply -var allow_destroy=true`, then `terraform destroy -var allow_destroy=true`.

### Not measured yet

- Looker Studio dashboard: in progress. The `logs.v_*` view definitions are in [`monitoring/bigquery_views.sql`](monitoring/bigquery_views.sql); the built-in `/dashboard` reads the same logs
- gemini-3.5-flash on the full sets (needs a paid tier or several days of free quota)

## Limitations

- **Synthetic data only.** The data, anomalies and question sets were all written for this project, so real contact-center data will be messier (missing intervals, renamed queues, overlapping causes).
- **Small evaluation sets.** Held-out n = 12, golden n = 60 (used as a dev set), adversarial n = 15. One miss moves the held-out score by 8 points.
- **Root-cause and agent thresholds were tuned on the same data** they are scored on, so the 4 of 4 results are optimistic. Only four anomalies are planted, each with a single dominant driver.
- **Human review is n = 1 draft per round**, with the project owner as the only reviewer.
- **Cost is a lower bound**: thinking tokens were not logged for the reported runs, and all real spend was on free tiers.
- **gemini-3.5-flash was only partly evaluated** (21 golden questions) because of free-tier quota.
- **Cloud deployment is currently torn down**; the numbers above were measured while it ran (2026-11-15/16).
- **Airflow DAG** loads and renders in Airflow 2.10.5 but was not run on Composer.

