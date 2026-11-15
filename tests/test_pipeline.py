"""The Cloud Run pipeline and the Airflow DAG must load the same raw columns the generator writes."""
from pipeline.daily import COLUMNS, PARTITIONED
from tests.test_airflow_dag import dag_columns


def test_pipeline_columns_match_dag():
    assert COLUMNS == dag_columns()
    assert set(PARTITIONED) | {"agents"} == set(COLUMNS)
