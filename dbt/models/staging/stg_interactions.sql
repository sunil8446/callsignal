-- Typed call segments, deduplicated: keep the most recently ingested copy of each segment.
with typed as (
    select
        segment_id,
        interaction_id,
        cast(segment_seq as integer)          as segment_seq,
        nullif(agent_id, '')                  as agent_id,
        queue,
        call_reason,
        cast(start_ts as {{ ts_type() }})           as start_ts,
        cast(nullif(answer_ts, '') as {{ ts_type() }}) as answer_ts,
        cast(end_ts as {{ ts_type() }})             as end_ts,
        cast(hold_seconds as integer)         as hold_seconds,
        cast(acw_seconds as integer)          as acw_seconds,
        lower(abandoned) = 'true'             as abandoned,
        lower(transferred) = 'true'           as transferred,
        cast(ingested_at as {{ ts_type() }})        as ingested_at
    from {{ source('raw', 'interactions') }}
),

ranked as (
    select *, row_number() over (partition by segment_id order by ingested_at desc) as _rn
    from typed
)

select
    segment_id, interaction_id, segment_seq, agent_id, queue, call_reason,
    start_ts, answer_ts, end_ts, hold_seconds, acw_seconds,
    abandoned, transferred, ingested_at
from ranked
where _rn = 1
