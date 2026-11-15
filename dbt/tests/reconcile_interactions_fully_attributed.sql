-- Reconciliation: every interaction lands in exactly one queue interval (none dropped by the forecast spine),
-- and the driver view sums back to the same totals.
with fact as (
    select sum(case when is_handled then 1 else 0 end) as handled,
           sum(coalesce(handle_seconds, 0))           as handle_s
    from {{ ref('fct_interactions') }}
),
queue_view as (
    select sum(handled_contacts) as handled, sum(total_handle_seconds) as handle_s
    from {{ ref('gov_queue_daily') }}
),
agent_view as (
    select sum(handled_contacts) as handled, sum(total_handle_seconds) as handle_s
    from {{ ref('gov_agent_daily') }}
),
driver_view as (
    select sum(handled_contacts) as handled, sum(total_handle_seconds) as handle_s
    from {{ ref('gov_contacts_interval') }}
)
select 'queue_view' as view_name, f.handled, q.handled as view_handled from fact f, queue_view q
where f.handled <> q.handled or f.handle_s <> q.handle_s
union all
select 'driver_view', f.handled, d.handled from fact f, driver_view d
where f.handled <> d.handled or f.handle_s <> d.handle_s
union all
select 'agent_view', f.handled, a.handled from fact f, agent_view a
where f.handled <> a.handled or f.handle_s <> a.handle_s
