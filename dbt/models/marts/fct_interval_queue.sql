-- Queue x 30-minute interval. The forecast provides the spine so zero-volume intervals still exist.
with spine as (
    select queue, interval_start, forecast_offered, forecast_aht_seconds
    from {{ ref('stg_forecasts') }}
),

actual as (
    select
        queue,
        interval_start,
        sum(case when is_offered then 1 else 0 end)            as offered_contacts,
        sum(case when is_handled then 1 else 0 end)            as handled_contacts,
        sum(case when is_abandoned then 1 else 0 end)          as abandoned_contacts,
        sum(case when is_short_abandon then 1 else 0 end)      as short_abandons,
        sum(case when is_answered_within_sl then 1 else 0 end) as answered_within_sl,
        sum(case when is_handled then wait_seconds else 0 end) as total_answer_wait_seconds,
        sum(coalesce(handle_seconds, 0))                       as total_handle_seconds,
        sum(case when transferred then 1 else 0 end)           as transferred_contacts
    from {{ ref('fct_interactions') }}
    group by queue, interval_start
)

select
    s.queue,
    s.interval_start,
    cast(s.interval_start as date)                    as interval_date,
    {{ hhmm('s.interval_start') }}                    as interval_time,
    coalesce(a.offered_contacts, 0)                   as offered_contacts,
    coalesce(a.handled_contacts, 0)                   as handled_contacts,
    coalesce(a.abandoned_contacts, 0)                 as abandoned_contacts,
    coalesce(a.short_abandons, 0)                     as short_abandons,
    coalesce(a.answered_within_sl, 0)                 as answered_within_sl,
    coalesce(a.total_answer_wait_seconds, 0)          as total_answer_wait_seconds,
    coalesce(a.total_handle_seconds, 0)               as total_handle_seconds,
    coalesce(a.transferred_contacts, 0)               as transferred_contacts,
    s.forecast_offered,
    s.forecast_aht_seconds,
    abs(coalesce(a.offered_contacts, 0) - s.forecast_offered) as forecast_abs_error
from spine s
left join actual a using (queue, interval_start)
