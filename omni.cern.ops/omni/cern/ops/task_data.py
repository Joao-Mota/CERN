from __future__ import annotations

from .catalog_service import load_catalog_for_stage
from .task_csv_service import (
    get_tasks_for_layout_name as _get_tasks_for_layout_name,
    load_task_csv,
    clear_task_csv_index,
    get_task_csv_stats,
    is_task_csv_index_ready,
    rebuild_task_matches,
)


def load_task_csv_data(task_csv_path: str) -> None:
    load_task_csv(task_csv_path)


def rebuild_task_csv_matches_for_stage() -> None:
    catalog = load_catalog_for_stage()
    if not catalog:
        rebuild_task_matches([])
        return

    names = []
    seen = set()

    for item in catalog.get("items", []):
        name = item.get("element_layout_name")
        if name and name not in seen:
            names.append(name)
            seen.add(name)

    rebuild_task_matches(names)


def clear_task_csv_data() -> None:
    clear_task_csv_index()


def task_csv_data_ready() -> bool:
    return is_task_csv_index_ready()


def get_tasks_for_layout_name(layout_name: str | None):
    return _get_tasks_for_layout_name(layout_name)


def get_task_csv_data_stats():
    return get_task_csv_stats()
