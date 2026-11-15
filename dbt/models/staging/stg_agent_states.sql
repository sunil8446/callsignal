select
    agent_id,
    cast(interval_start as {{ ts_type() }})           as interval_start,
    actual_state,
    cast(seconds_in_scheduled_state as integer) as seconds_in_scheduled_state
from {{ source('raw', 'agent_states') }}
