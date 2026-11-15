select
    agent_id,
    cast(schedule_date as date)        as schedule_date,
    cast(interval_start as {{ ts_type() }})  as interval_start,
    planned_state,
    cast(scheduled_seconds as integer) as scheduled_seconds
from {{ source('raw', 'schedules') }}
