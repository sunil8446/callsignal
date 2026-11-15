-- Agent x scheduled 30-minute interval: planned vs actual state for adherence.
select
    sch.agent_id,
    sch.schedule_date,
    sch.interval_start,
    {{ hhmm('sch.interval_start') }}                     as interval_time,
    ag.site,
    ag.primary_queue,
    {{ tenure_band('ag.hire_date', 'sch.schedule_date') }} as tenure_band,
    sch.planned_state,
    coalesce(st.actual_state, 'unknown')                 as actual_state,
    sch.scheduled_seconds,
    coalesce(st.seconds_in_scheduled_state, 0)           as adherent_seconds
from {{ ref('stg_schedules') }} sch
left join {{ ref('stg_agent_states') }} st using (agent_id, interval_start)
join {{ ref('stg_agents') }} ag using (agent_id)
