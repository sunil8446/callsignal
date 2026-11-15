-- GOVERNED. Queue x 30-minute interval. To aggregate, SUM the count/seconds columns
-- and recompute ratios; never average service_level / aht_seconds / etc.
select
    queue,
    interval_date                       as date,
    interval_time,
    interval_start,
    {{ weekday_name('interval_date') }} as weekday,
    {{ queue_metric_columns() }},
    sum(forecast_offered)               as forecast_offered,
    sum(forecast_abs_error)             as forecast_abs_error,
    1 - {{ safe_ratio('sum(forecast_abs_error)', 'sum(offered_contacts)') }} as forecast_accuracy
from {{ ref('fct_interval_queue') }}
group by queue, interval_date, interval_time, interval_start
