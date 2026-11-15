-- GOVERNED. The "data complete through" timestamp reported with every answer.
select
    max(interaction_date) as data_complete_through,
    max(start_ts)         as latest_contact_ts
from {{ ref('fct_interactions') }}
