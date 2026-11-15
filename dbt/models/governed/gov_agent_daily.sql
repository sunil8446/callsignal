-- GOVERNED. Agent x day: schedule adherence plus contacts the agent answered first.
with adherence as (
    select
        agent_id,
        schedule_date            as date,
        site,
        primary_queue,
        tenure_band,
        sum(scheduled_seconds)   as scheduled_seconds,
        sum(adherent_seconds)    as adherent_seconds,
        sum(case when actual_state = 'absent' then 1 else 0 end) as absent_intervals
    from {{ ref('fct_agent_interval') }}
    group by agent_id, schedule_date, site, primary_queue, tenure_band
),

handled as (
    select
        agent_id,
        interaction_date              as date,
        count(*)                      as handled_contacts,
        sum(handle_seconds)           as total_handle_seconds
    from {{ ref('fct_interactions') }}
    where is_handled
    group by agent_id, interaction_date
)

select
    a.agent_id,
    a.date,
    {{ weekday_name('a.date') }}  as weekday,
    a.site,
    a.primary_queue,
    a.tenure_band,
    a.scheduled_seconds,
    a.adherent_seconds,
    a.absent_intervals,
    {{ safe_ratio('a.adherent_seconds', 'a.scheduled_seconds') }} as schedule_adherence,
    coalesce(h.handled_contacts, 0)     as handled_contacts,
    coalesce(h.total_handle_seconds, 0) as total_handle_seconds,
    {{ safe_ratio('h.total_handle_seconds', 'h.handled_contacts') }} as aht_seconds
from adherence a
left join handled h using (agent_id, date)
