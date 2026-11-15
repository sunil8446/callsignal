"""metrics.yml is the source of truth; dbt vars and governed views must agree with it."""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
catalog = yaml.safe_load((ROOT / "metrics.yml").read_text())
project = yaml.safe_load((ROOT / "dbt" / "dbt_project.yml").read_text())
governed = yaml.safe_load((ROOT / "dbt" / "models" / "governed" / "_governed.yml").read_text())


def test_thresholds_match_catalog():
    for key in ("service_level_threshold_seconds", "short_abandon_threshold_seconds"):
        assert project["vars"][key] == catalog[key]


def test_catalog_only_references_governed_views():
    allowed = {m["name"] for m in governed["models"]}
    for name, metric in catalog["metrics"].items():
        assert set(metric["governed_views"]) <= allowed, name
