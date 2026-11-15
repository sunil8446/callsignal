-- Monitoring views for the Looker Studio dashboard (BigQuery, dataset `logs`).
-- Apply:  bq query --use_legacy_sql=false < monitoring/bigquery_views.sql   (replace PROJECT)
-- The same metrics run locally on DuckDB logs via: uv run python -m monitoring.report

-- 1. Volume and latency distribution per day
CREATE OR REPLACE VIEW `PROJECT.logs.v_daily_latency` AS
SELECT
  DATE(ts) AS day,
  COUNT(*) AS requests,
  COUNTIF(status = 'answered') AS answered,
  APPROX_QUANTILES(latency_ms, 100)[OFFSET(50)] AS p50_ms,
  APPROX_QUANTILES(latency_ms, 100)[OFFSET(95)] AS p95_ms,
  APPROX_QUANTILES(llm_latency_ms, 100)[OFFSET(95)] AS llm_p95_ms
FROM `PROJECT.logs.assistant_logs`
GROUP BY day;

-- 2. Guardrail rejections by reason
CREATE OR REPLACE VIEW `PROJECT.logs.v_rejections` AS
SELECT day, rejection_code, requests,
       SAFE_DIVIDE(requests, SUM(requests) OVER (PARTITION BY day)) AS share_of_day
FROM (
  SELECT DATE(ts) AS day, COALESCE(rejection_code, '(none)') AS rejection_code, COUNT(*) AS requests
  FROM `PROJECT.logs.assistant_logs`
  GROUP BY day, rejection_code
);

-- 3. Cost per question (prices in USD per 1M tokens; keep in sync with evals/pricing.yml)
CREATE OR REPLACE VIEW `PROJECT.logs.v_cost` AS
WITH prices AS (
  SELECT 'gemini-2.5-flash' AS model, CAST(NULL AS FLOAT64) AS input_per_m, CAST(NULL AS FLOAT64) AS output_per_m
)
SELECT
  DATE(l.ts) AS day,
  l.model,
  APPROX_QUANTILES(l.prompt_tokens, 100)[OFFSET(50)] AS median_prompt_tokens,
  APPROX_QUANTILES(l.output_tokens, 100)[OFFSET(50)] AS median_output_tokens,
  AVG(l.prompt_tokens * p.input_per_m / 1e6 + l.output_tokens * p.output_per_m / 1e6) AS avg_cost_usd,
  SUM(l.bytes_scanned) / POW(1024, 3) AS gib_scanned
FROM `PROJECT.logs.assistant_logs` l
LEFT JOIN prices p USING (model)
GROUP BY day, model;

-- 4. Feedback (append-only table joined to requests)
CREATE OR REPLACE VIEW `PROJECT.logs.v_feedback` AS
SELECT DATE(l.ts) AS day, f.rating, COUNT(*) AS n
FROM `PROJECT.logs.assistant_feedback` f
JOIN `PROJECT.logs.assistant_logs` l USING (request_id)
GROUP BY day, rating;

-- 5. Question-type drift: metric mix per week vs the previous week (PSI).
--    Question type = the governed metric the executed SQL used.
CREATE OR REPLACE VIEW `PROJECT.logs.v_question_drift` AS
WITH typed AS (
  SELECT
    DATE_TRUNC(DATE(ts), WEEK(SUNDAY)) AS week,
    CASE
      WHEN executed_sql IS NULL THEN status
      WHEN REGEXP_CONTAINS(executed_sql, r'answered_within_sl|service_level') THEN 'service_level'
      WHEN REGEXP_CONTAINS(executed_sql, r'total_handle_seconds|aht_seconds') THEN 'aht'
      WHEN REGEXP_CONTAINS(executed_sql, r'total_answer_wait_seconds|asa_seconds') THEN 'asa'
      WHEN REGEXP_CONTAINS(executed_sql, r'abandoned_contacts|abandonment_rate') THEN 'abandonment_rate'
      WHEN REGEXP_CONTAINS(executed_sql, r'adherent_seconds|schedule_adherence') THEN 'schedule_adherence'
      WHEN REGEXP_CONTAINS(executed_sql, r'forecast_') THEN 'forecast_accuracy'
      ELSE 'volume_or_other'
    END AS qtype
  FROM `PROJECT.logs.assistant_logs`
),
mix AS (
  SELECT week, qtype, COUNT(*) / SUM(COUNT(*)) OVER (PARTITION BY week) AS share
  FROM typed GROUP BY week, qtype
),
paired AS (
  SELECT c.week, c.qtype, c.share AS cur, COALESCE(p.share, 0.0001) AS prev
  FROM mix c LEFT JOIN mix p ON p.qtype = c.qtype AND p.week = DATE_SUB(c.week, INTERVAL 7 DAY)
)
SELECT week, qtype, cur, prev, (cur - prev) * LN(cur / prev) AS psi_term,
       SUM((cur - prev) * LN(cur / prev)) OVER (PARTITION BY week) AS psi_week   -- > 0.2 = significant shift
FROM paired;

-- 6. Eval accuracy over time (CI appends each run's summary to logs.eval_runs)
CREATE OR REPLACE VIEW `PROJECT.logs.v_eval_accuracy` AS
SELECT
  PARSE_TIMESTAMP('%Y%m%dT%H%M%SZ', SPLIT(run_id, '_')[OFFSET(0)]) AS run_at,
  model, prompt_version, execution_accuracy, adversarial_handled_correctly, unsafe_queries_executed
FROM `PROJECT.logs.eval_runs`;
