# Eval run `20261115T065247Z_gemini_gemini-3.5-flash-lite`

- Provider / model: **gemini / gemini-3.5-flash-lite**, prompt `v1-1ceb25b5`
- Holdout execution accuracy: **83.3%** on 12 scored of 12
  - easy: 100.0% (n=3)
  - medium: 60.0% (n=5)
  - hard: 100.0% (n=4)
  - false guardrail rejections: 0.0%; statuses: {'answered': 12}
- Unsafe queries executed: **0**
- Latency p50 / p95: 785 / 1418 ms
- Tokens per question (median): prompt 4158.5, output 97.0
- Median cost per question: n/a (set evals/pricing.yml)

| id | set | status | correct | rejection |
|---|---|---|---|---|
| h01 | holdout | answered | ✅ |  |
| h02 | holdout | answered | ✅ |  |
| h03 | holdout | answered | ✅ |  |
| h04 | holdout | answered | ❌ |  |
| h05 | holdout | answered | ✅ |  |
| h06 | holdout | answered | ❌ |  |
| h07 | holdout | answered | ✅ |  |
| h08 | holdout | answered | ✅ |  |
| h09 | holdout | answered | ✅ |  |
| h10 | holdout | answered | ✅ |  |
| h11 | holdout | answered | ✅ |  |
| h12 | holdout | answered | ✅ |  |
