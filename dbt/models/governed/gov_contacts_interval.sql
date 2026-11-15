-- GOVERNED. Contacts by every allowed driver dimension at 30-minute grain:
-- date x interval x queue x call_reason x site x tenure_band. Used for slicing
-- AHT / SL / ASA / abandonment by reason, site or tenure, and by the root-cause engine.
-- site and tenure_band are '(unanswered)' for abandoned contacts (no agent).
with f as (
    select
        *,
        case when is_offered then 1 else 0 end            as offered_contacts,
        case when is_handled then 1 else 0 end            as handled_contacts,
        case when is_abandoned then 1 else 0 end          as abandoned_contacts,
        case when is_answered_within_sl then 1 else 0 end as answered_within_sl,
        case when is_handled then wait_seconds else 0 end as total_answer_wait_seconds,
        coalesce(handle_seconds, 0)                       as total_handle_seconds
    from {{ ref('fct_interactions') }}
)

select
    interaction_date                         as date,
    {{ hhmm('interval_start') }}             as interval_time,
    interval_start,
    {{ weekday_name('interaction_date') }}   as weekday,
    queue,
    call_reason,
    coalesce(site, '(unanswered)')           as site,
    coalesce(tenure_band, '(unanswered)')    as tenure_band,
    {{ queue_metric_columns() }}
from f
group by interaction_date, interval_start, queue, call_reason,
         coalesce(site, '(unanswered)'), coalesce(tenure_band, '(unanswered)')
