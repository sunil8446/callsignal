-- GOVERNED. Queue x day. To aggregate, SUM the count/seconds columns and recompute ratios.
select
    queue,
    interval_date                       as date,
    {{ weekday_name('interval_date') }} as weekday,
    {{ queue_metric_columns() }},
    sum(forecast_offered)               as forecast_offered,
    sum(forecast_abs_error)             as forecast_abs_error,
    1 - {{ safe_ratio('sum(forecast_abs_error)', 'sum(offered_contacts)') }} as forecast_accuracy,
    {{ safe_ratio('sum(forecast_offered) - sum(offered_contacts)', 'sum(offered_contacts)') }} as forecast_bias
from {{ ref('fct_interval_queue') }}
group by queue, interval_date
