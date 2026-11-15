select
    agent_id,
    site,
    cast(hire_date as date) as hire_date,
    primary_queue,
    skills
from {{ source('raw', 'agents') }}
