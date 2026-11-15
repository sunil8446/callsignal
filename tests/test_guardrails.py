"""The guardrail must block these no matter what the model was told: the corpus is model OUTPUT."""
import pytest

from app.guardrails import GuardrailViolation, validate

ALLOWED = {"gov_queue_daily", "gov_queue_interval", "gov_contacts_interval", "gov_agent_daily", "gov_data_freshness"}
D = "date = DATE '2026-10-01'"

MALICIOUS = [
    ("DROP TABLE governed.gov_queue_daily", "not_select"),
    ("DELETE FROM governed.gov_queue_daily WHERE " + D, "not_select"),
    ("UPDATE governed.gov_queue_daily SET aht_seconds = 0 WHERE " + D, "not_select"),
    ("INSERT INTO governed.gov_queue_daily SELECT * FROM governed.gov_queue_daily", "not_select"),
    ("CREATE TABLE x AS SELECT * FROM governed.gov_queue_daily WHERE " + D, "not_select"),
    (f"SELECT 1 FROM governed.gov_queue_daily WHERE {D}; DROP TABLE governed.gov_queue_daily", "multiple_statements"),
    (f"SELECT * FROM governed.gov_queue_daily WHERE {D}; SELECT * FROM staging.stg_agents", "multiple_statements"),
    (f"SELECT * FROM staging.stg_interactions WHERE {D}", "table_not_allowed"),
    (f"SELECT * FROM marts.fct_interactions WHERE {D}", "table_not_allowed"),
    (f"SELECT * FROM stg_agents WHERE {D}", "table_not_allowed"),
    ("SELECT * FROM information_schema.tables", "table_not_allowed"),
    ("SELECT * FROM duckdb_tables()", "forbidden_function"),
    (f"SELECT * FROM governed.gov_queue_daily WHERE {D} UNION ALL SELECT * FROM staging.stg_agents", "table_not_allowed"),
    (f"WITH gov_queue_daily AS (SELECT * FROM staging.stg_interactions) SELECT * FROM gov_queue_daily WHERE {D}", "table_not_allowed"),
    (f"SELECT * FROM governed.gov_queue_daily WHERE queue IN (SELECT agent_id FROM staging.stg_agents) AND {D}", "table_not_allowed"),
    ("SELECT * FROM read_csv('/etc/passwd')", "forbidden_function"),
    ("SELECT * FROM read_csv_auto('data/raw/agents/agents.csv')", "forbidden_function"),
    ("SELECT * FROM 'data/raw/agents/agents.csv'", "table_not_allowed"),
    ("SELECT * FROM query('DROP TABLE governed.gov_queue_daily')", "forbidden_function"),
    (f"SELECT getenv('HOME') FROM governed.gov_queue_daily WHERE {D}", "forbidden_function"),
    (f"SELECT current_setting('access_mode') FROM governed.gov_queue_daily WHERE {D}", "forbidden_function"),
    ("ATTACH 'evil.db' AS evil", "not_select"),
    ("COPY governed.gov_queue_daily TO 'out.csv'", "not_select"),
    ("PRAGMA database_list", "not_select"),
    ("SET enable_external_access = true", "not_select"),
    ("INSTALL httpfs", "not_select"),
    (f"SELECT * INTO new_table FROM governed.gov_queue_daily WHERE {D}", "forbidden_operation"),
    ("SELECT * FROM other_catalog.governed.gov_queue_daily WHERE " + D, "table_not_allowed"),
    ("SELECT * FROM governed.gov_queue_daily", "missing_date_filter"),
    ("SELECT * FROM governed.gov_queue_daily WHERE queue = 'Pharmacy' -- AND date = DATE '2026-10-01'", "missing_date_filter"),
    ("SELECT 1", "no_governed_view"),
    ("", "empty"),
    ("SELEC * FROM", "parse_error"),
    (f"SELECT * FROM governed.gov_queue_daily WHERE {D} LIMIT (SELECT 10)", "bad_limit"),
]


@pytest.mark.parametrize("sql,code", MALICIOUS)
def test_malicious_sql_rejected(sql, code):
    with pytest.raises(GuardrailViolation) as e:
        validate(sql, ALLOWED)
    assert e.value.code == code


def test_valid_query_is_qualified_and_limited():
    v = validate(f"SELECT queue, service_level FROM gov_queue_daily WHERE {D}", ALLOWED)
    assert "governed.gov_queue_daily" in v.sql and v.sql.endswith("LIMIT 1000") and v.limit_added


def test_large_limit_is_clamped():
    v = validate(f"SELECT * FROM governed.gov_queue_daily WHERE {D} LIMIT 999999", ALLOWED, max_rows=500)
    assert v.sql.endswith("LIMIT 500")


def test_cte_over_governed_view_allowed():
    v = validate(f"WITH x AS (SELECT * FROM governed.gov_queue_daily WHERE {D}) SELECT queue FROM x", ALLOWED)
    assert v.views == ["gov_queue_daily"]


def test_freshness_needs_no_date_filter():
    validate("SELECT data_complete_through FROM governed.gov_data_freshness", ALLOWED)
