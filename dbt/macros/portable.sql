{# Adapter-dispatched helpers so models run on DuckDB locally and BigQuery in the cloud. #}

{% macro interval_30m(ts) -%}{{ adapter.dispatch('interval_30m', 'callsignal')(ts) }}{%- endmacro %}
{% macro default__interval_30m(ts) -%}time_bucket(interval 30 minute, {{ ts }}){%- endmacro %}
{% macro bigquery__interval_30m(ts) -%}
    datetime_add(datetime_trunc({{ ts }}, hour), interval div(extract(minute from {{ ts }}), 30) * 30 minute)
{%- endmacro %}

{% macro hhmm(ts) -%}{{ adapter.dispatch('hhmm', 'callsignal')(ts) }}{%- endmacro %}
{% macro default__hhmm(ts) -%}strftime({{ ts }}, '%H:%M'){%- endmacro %}
{% macro bigquery__hhmm(ts) -%}format_datetime('%H:%M', {{ ts }}){%- endmacro %}

{% macro weekday_name(d) -%}{{ adapter.dispatch('weekday_name', 'callsignal')(d) }}{%- endmacro %}
{% macro default__weekday_name(d) -%}dayname({{ d }}){%- endmacro %}
{% macro bigquery__weekday_name(d) -%}format_date('%A', {{ d }}){%- endmacro %}

{% macro seconds_between(a, b) -%}{{ dbt.datediff(a, b, 'second') }}{%- endmacro %}

{% macro safe_ratio(num, den) -%}cast({{ num }} as {{ dbt.type_float() }}) / nullif({{ den }}, 0){%- endmacro %}

{# Tenure band on a given date, per metrics.yml #}
{% macro tenure_band(hire_date, on_date) -%}
    case
        when {{ dbt.datediff(hire_date, on_date, 'day') }} < 183 then '0-6 months'
        when {{ dbt.datediff(hire_date, on_date, 'day') }} < 730 then '6-24 months'
        else '24+ months'
    end
{%- endmacro %}

{# Local wall-clock timestamps: TIMESTAMP in DuckDB, DATETIME (no time zone) in BigQuery. #}
{% macro ts_type() -%}{{ adapter.dispatch('ts_type', 'callsignal')() }}{%- endmacro %}
{% macro default__ts_type() -%}timestamp{%- endmacro %}
{% macro bigquery__ts_type() -%}datetime{%- endmacro %}
