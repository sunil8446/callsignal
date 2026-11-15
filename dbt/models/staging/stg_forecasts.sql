select
    queue,
    cast(interval_start as timestamp)       as interval_start,
    cast(forecast_offered as {{ dbt.type_float() }})        as forecast_offered,
    cast(forecast_aht_seconds as {{ dbt.type_float() }})    as forecast_aht_seconds,
    cast(forecast_created_at as timestamp)  as forecast_created_at
from {{ source('raw', 'forecasts') }}
