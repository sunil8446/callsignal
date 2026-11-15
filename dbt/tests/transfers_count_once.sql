-- Transferred calls must be one interaction whose handle time includes every answered leg.
select f.interaction_id
from {{ ref('fct_interactions') }} f
join (
    select interaction_id,
           sum(case when not abandoned
                    then {{ seconds_between('answer_ts', 'end_ts') }} + acw_seconds else 0 end) as legs_handle_s
    from {{ ref('stg_interactions') }}
    group by interaction_id
) s using (interaction_id)
where f.transferred and f.is_handled and f.handle_seconds <> s.legs_handle_s
