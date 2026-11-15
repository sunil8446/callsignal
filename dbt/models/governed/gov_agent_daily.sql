-- GOVERNED. Agent x day: schedule adherence plus contacts the agent answered first.
with adherence as (
    select
        agent_id,
        schedule_date            as date,
        tenure_band,
        sum(scheduled_seconds)   as scheduled_seconds,
        sum(adherent_seconds)    as adherent_seconds,
        sum(case when actual_state = 'absent' then 1 else 0 end) as absent_intervals
    from {{ ref('fct_agent_interval') }}
    group by agent_id, schedule_date, tenure_band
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

-- Full outer join: an agent who handled calls on an unscheduled day still counts.
select
    coalesce(a.agent_id, h.agent_id)               as agent_id,
    coalesce(a.date, h.date)                       as date,
    {{ weekday_name('coalesce(a.date, h.date)') }} as weekday,
    ag.site,
    ag.primary_queue,
    coalesce(a.tenure_band, {{ tenure_band('ag.hire_date', 'h.date') }}) as tenure_band,
    coalesce(a.scheduled_seconds, 0)    as scheduled_seconds,
    coalesce(a.adherent_seconds, 0)     as adherent_seconds,
    coalesce(a.absent_intervals, 0)     as absent_intervals,
    {{ safe_ratio('a.adherent_seconds', 'a.scheduled_seconds') }} as schedule_adherence,
    coalesce(h.handled_contacts, 0)     as handled_contacts,
    coalesce(h.total_handle_seconds, 0) as total_handle_seconds,
    {{ safe_ratio('h.total_handle_seconds', 'h.handled_contacts') }} as aht_seconds
from adherence a
full outer join handled h on a.agent_id = h.agent_id and a.date = h.date
join {{ ref('stg_agents') }} ag on ag.agent_id = coalesce(a.agent_id, h.agent_id)
