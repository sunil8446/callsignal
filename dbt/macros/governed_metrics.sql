{# Ratio metrics recomputed from additive components (never average a ratio). Formulas per metrics.yml. #}
{% macro queue_metric_columns() -%}
    sum(offered_contacts)          as offered_contacts,
    sum(handled_contacts)          as handled_contacts,
    sum(abandoned_contacts)        as abandoned_contacts,
    sum(answered_within_sl)        as answered_within_sl,
    sum(total_answer_wait_seconds) as total_answer_wait_seconds,
    sum(total_handle_seconds)      as total_handle_seconds,
    {{ safe_ratio('sum(answered_within_sl)', 'sum(offered_contacts)') }}          as service_level,
    {{ safe_ratio('sum(total_answer_wait_seconds)', 'sum(handled_contacts)') }}   as asa_seconds,
    {{ safe_ratio('sum(total_handle_seconds)', 'sum(handled_contacts)') }}        as aht_seconds,
    {{ safe_ratio('sum(abandoned_contacts)', 'sum(offered_contacts)') }}          as abandonment_rate
{%- endmacro %}
