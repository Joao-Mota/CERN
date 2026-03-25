from __future__ import annotations

from typing import Optional, List, Dict
from .task_csv_index import TaskCsvIndex


_INDEX: TaskCsvIndex | None = None


def _require_index() -> TaskCsvIndex:
    global _INDEX
    if _INDEX is None:
        _INDEX = TaskCsvIndex()
    return _INDEX


def load_task_csv(task_csv_path: str) -> None:
    idx = _require_index()
    idx.load_task_csv(task_csv_path)


def rebuild_task_matches(known_layout_names: List[str]) -> None:
    idx = _require_index()
    idx.rebuild_matches(known_layout_names)


def clear_task_csv_index() -> None:
    global _INDEX
    _INDEX = None


def is_task_csv_index_ready() -> bool:
    return _INDEX is not None and len(_INDEX.tasks_by_id) > 0


def get_tasks_for_layout_name(layout_name: Optional[str]) -> List[Dict]:
    if _INDEX is None:
        return []
    return _INDEX.get_tasks_for_layout_name(layout_name)


def get_task_csv_stats() -> dict:
    if _INDEX is None:
        return {
            "ready": False,
            "tasks_total": 0,
            "tasks_matched_via_task_name": 0,
            "tasks_unmatched": 0,
        }

    stats = _INDEX.get_stats()
    stats["ready"] = True
    return stats
