-- Reconciliation: daily counts must equal the sum of their intervals, for every queue and day.
with i as (
    select queue, date,
           sum(offered_contacts) as offered, sum(handled_contacts) as handled,
           sum(abandoned_contacts) as abandoned, sum(total_handle_seconds) as handle_s
    from {{ ref('gov_queue_interval') }}
    group by queue, date
)
select d.queue, d.date
from {{ ref('gov_queue_daily') }} d
full outer join i using (queue, date)
where d.handled_contacts is distinct from i.handled
   or d.offered_contacts is distinct from i.offered
   or d.abandoned_contacts is distinct from i.abandoned
   or d.total_handle_seconds is distinct from i.handle_s
