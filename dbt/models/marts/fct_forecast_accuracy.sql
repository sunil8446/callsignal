-- Queue x day forecast accuracy (1 - WAPE), from interval-level absolute errors.
select
    queue,
    interval_date,
    sum(offered_contacts)   as actual_offered,
    sum(forecast_offered)   as forecast_offered,
    sum(forecast_abs_error) as forecast_abs_error,
    1 - {{ safe_ratio('sum(forecast_abs_error)', 'sum(offered_contacts)') }}                  as forecast_accuracy,
    {{ safe_ratio('sum(forecast_offered) - sum(offered_contacts)', 'sum(offered_contacts)') }} as forecast_bias
from {{ ref('fct_interval_queue') }}
group by queue, interval_date
