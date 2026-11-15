import pytest

from app.config import Settings


@pytest.fixture(scope="session")
def settings():
    s = Settings()
    if not s.warehouse_path.exists():
        pytest.skip("warehouse not built: run the generator and `dbt build` first")
    return s


@pytest.fixture(scope="session")
def executor(settings):
    from app.executor import DuckDBExecutor
    return DuckDBExecutor(settings.warehouse_path, timeout_s=10)
