"""Loads the metric catalog and governed-view schemas: the only context the model gets."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

# Output column -> catalog metric key, used to attach definitions deterministically.
COLUMN_TO_METRIC = {
    "service_level": "service_level",
    "aht_seconds": "aht",
    "asa_seconds": "asa",
    "abandonment_rate": "abandonment_rate",
    "schedule_adherence": "schedule_adherence",
    "forecast_accuracy": "forecast_accuracy",
    "offered_contacts": "offered_contacts",
    "handled_contacts": "handled_contacts",
}


@dataclass
class ViewSchema:
    name: str
    description: str
    columns: list[tuple[str, str]]  # (name, type)


@dataclass
class Catalog:
    raw_yaml: str
    metrics: dict
    base_measures: dict
    views: dict[str, ViewSchema]

    @property
    def allowed_views(self) -> set[str]:
        return set(self.views)

    def definition(self, key: str) -> dict | None:
        m = self.metrics.get(key) or self.base_measures.get(key)
        if not m:
            return None
        return {"metric": key, "label": m["label"], "definition": " ".join(m["definition"].split()), "formula": m["formula"]}


def load_catalog(metrics_path: Path, governed_yml: Path, columns_by_view: dict[str, list[tuple[str, str]]]) -> Catalog:
    raw = metrics_path.read_text()
    parsed = yaml.safe_load(raw)
    governed = yaml.safe_load(governed_yml.read_text())["models"]
    views = {}
    for m in governed:
        if not m.get("meta", {}).get("assistant_queryable"):
            continue
        if m["name"] not in columns_by_view:
            raise RuntimeError(f"governed view {m['name']} not found in warehouse; run dbt build")
        views[m["name"]] = ViewSchema(m["name"], m.get("description", ""), columns_by_view[m["name"]])
    return Catalog(raw, parsed["metrics"], parsed["base_measures"], views)
