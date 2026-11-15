-- One row per interaction (customer contact), per metrics.yml:
--   * attributed to the entry queue / first segment's interval, reason and agent
--   * handle time summed across all answered segments, so transfers count once
with seg as (
    select * from {{ ref('stg_interactions') }}
),

first_seg as (
    select * from seg where segment_seq = 1
),

legs as (
    select
        interaction_id,
        count(*) as n_segments,
        sum(case when not abandoned then {{ seconds_between('answer_ts', 'end_ts') }} - hold_seconds else 0 end) as talk_seconds,
        sum(case when not abandoned then hold_seconds else 0 end) as hold_seconds,
        sum(case when not abandoned then acw_seconds else 0 end) as acw_seconds
    from seg
    group by interaction_id
),

base as (
    select
        f.interaction_id,
        cast(f.start_ts as date)            as interaction_date,
        {{ interval_30m('f.start_ts') }}    as interval_start,
        f.queue,
        f.call_reason,
        f.agent_id,
        a.site,
        case when f.agent_id is not null
             then {{ tenure_band('a.hire_date', 'cast(f.start_ts as date)') }} end as tenure_band,
        f.start_ts,
        f.answer_ts,
        f.abandoned,
        f.transferred,
        {{ seconds_between('f.start_ts', 'coalesce(f.answer_ts, f.end_ts)') }} as wait_seconds,
        l.n_segments,
        l.talk_seconds,
        l.hold_seconds,
        l.acw_seconds
    from first_seg f
    join legs l using (interaction_id)
    left join {{ ref('stg_agents') }} a using (agent_id)
)

select
    *,
    abandoned and wait_seconds <  {{ var('short_abandon_threshold_seconds') }}       as is_short_abandon,
    not (abandoned and wait_seconds < {{ var('short_abandon_threshold_seconds') }})  as is_offered,
    not abandoned                                                                    as is_handled,
    abandoned and wait_seconds >= {{ var('short_abandon_threshold_seconds') }}       as is_abandoned,
    not abandoned and wait_seconds <= {{ var('service_level_threshold_seconds') }}   as is_answered_within_sl,
    case when not abandoned then talk_seconds + hold_seconds + acw_seconds end       as handle_seconds
from base
