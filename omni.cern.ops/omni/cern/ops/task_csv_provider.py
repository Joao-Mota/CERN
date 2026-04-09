"""
CSV-based task provider.

Loads tasks from a CSV file and searches them on demand when a scene
element is selected.  No batch pre-matching is needed — the CSV is small
enough to scan in real time.

This implementation will later be replaced (or supplemented) by a
database provider that queries a live DB instead of a file.
"""

from __future__ import annotations

import csv
from typing import Any, Dict, List, Optional

from .task_provider import TaskProvider


def _norm(value: Optional[str]) -> str:
    """Normalize a string for case-insensitive matching."""
    if value is None:
        return ""
    return value.strip().upper()


class TaskCsvProvider(TaskProvider):
    def __init__(self):
        self._tasks: List[Dict[str, Any]] = []
        self._source_path: Optional[str] = None

    def load(self, source: str, **kwargs) -> None:
        """Load all tasks from a CSV file into memory."""
        self._tasks = []
        self._source_path = source

        with open(source, newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            for row in reader:
                row_id = (row.get("ID") or "").strip()
                if row_id:
                    self._tasks.append(dict(row))

        print(f"[TaskCsvProvider] loaded {len(self._tasks)} tasks from {source}")

    def is_ready(self) -> bool:
        return len(self._tasks) > 0

    def get_tasks_for_element(
        self,
        element_name: Optional[str] = None,
        document_number: Optional[str] = None,
        prim_name: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Search loaded tasks for any that mention the given element.

        Matching is done on element_name (element_layout_name) only.
        Case-insensitive substring search against TASK.NAME.
        """
        if not self._tasks:
            return []

        query = _norm(element_name)
        if not query:
            return []

        matched: List[Dict[str, Any]] = []
        for task in self._tasks:
            task_name = _norm(task.get("NAME"))
            if query in task_name:
                matched.append(dict(task))

        return matched

    def get_stats(self) -> Dict[str, Any]:
        return {
            "ready": self.is_ready(),
            "provider": "csv",
            "source": self._source_path or "",
            "tasks_total": len(self._tasks),
        }

    def close(self) -> None:
        self._tasks = []
        self._source_path = None
