"""
CSV-based task provider.

Loads tasks from a CSV file and searches them on demand when a scene
element is selected. This version is intentionally shaped like a future
DB-backed provider: callers ask for tasks, task IDs, and task target
identifiers through the same interface regardless of the storage backend.
"""

from __future__ import annotations

import csv
import re
from typing import Any, Dict, List, Optional

from .task_provider import TaskProvider


_TASK_NAME_TARGET_PATTERNS = [
    re.compile(r"\b[A-Z0-9]{2,}(?:\.[A-Z0-9]+)+\b"),
]


def _norm(value: Optional[str]) -> str:
    """Normalize a string for case-insensitive matching."""
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value).strip()).upper()


def _clean_row(row: Dict[str, Any]) -> Dict[str, Any]:
    cleaned: Dict[str, Any] = {}
    for key, value in (row or {}).items():
        k = str(key).strip() if key is not None else ""
        cleaned[k] = value.strip() if isinstance(value, str) else value
    return cleaned


def _split_multi_value(value: Optional[str]) -> List[str]:
    if value is None:
        return []
    text = str(value).strip()
    if not text:
        return []
    parts = [p.strip() for p in re.split(r"[;|]", text) if p and p.strip()]
    return parts or [text]


def _extract_name_targets(task_name: Optional[str]) -> List[str]:
    text = str(task_name or "").strip().upper()
    if not text:
        return []

    seen = set()
    matches: List[str] = []
    for pattern in _TASK_NAME_TARGET_PATTERNS:
        for match in pattern.findall(text):
            value = match.strip()
            if not value or value in seen:
                continue
            seen.add(value)
            matches.append(value)
    return matches


class TaskCsvProvider(TaskProvider):
    """CSV implementation of the task-provider contract."""

    TARGET_FIELD_ALIASES = {
        "document_number": ["TARGET_DOCUMENT_NUMBER", "DOCUMENT_NUMBER", "DOC_NUMBER"],
        "layout_name": ["TARGET_LAYOUT_NAME", "LAYOUT_NAME"],
        "element_layout_name": [
            "TARGET_ELEMENT_LAYOUT_NAME",
            "TARGET_ELEMENT_NAME",
            "ELEMENT_LAYOUT_NAME",
            "ELEMENT_NAME",
        ],
        "prim_path": ["TARGET_PRIM_PATH", "PRIM_PATH"],
        "prim_name": ["TARGET_PRIM_NAME", "PRIM_NAME"],
        "query": ["TARGET_QUERY", "QUERY"],
        "label": ["TARGET_LABEL", "LABEL"],
    }

    SEARCH_FIELDS = [
        "ID",
        "NAME",
        "DESCRIPTION",
        "WORKTYPE_PROJECT",
        "LOCATION",
        "TECHNICAL_RESPONSIBLE",
        "TARGET_DOCUMENT_NUMBER",
        "TARGET_LAYOUT_NAME",
        "TARGET_ELEMENT_LAYOUT_NAME",
        "TARGET_PRIM_NAME",
        "TARGET_QUERY",
        "DOCUMENT_NUMBER",
        "LAYOUT_NAME",
        "ELEMENT_LAYOUT_NAME",
        "PRIM_NAME",
        "QUERY",
    ]

    def __init__(self):
        self._tasks: List[Dict[str, Any]] = []
        self._tasks_by_id: Dict[str, Dict[str, Any]] = {}
        self._source_path: Optional[str] = None

    def load(self, source: str, **kwargs) -> None:
        """Load all tasks from a CSV file into memory."""
        self._tasks = []
        self._tasks_by_id = {}
        self._source_path = source

        with open(source, newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            for row in reader:
                cleaned = _clean_row(dict(row))
                row_id = (cleaned.get("ID") or "").strip()
                if not row_id:
                    continue
                self._tasks.append(cleaned)
                self._tasks_by_id[_norm(row_id)] = cleaned

        print(f"[TaskCsvProvider] loaded {len(self._tasks)} tasks from {source}")

    def is_ready(self) -> bool:
        return len(self._tasks) > 0

    def _copy_task(self, task: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        return dict(task) if task else None

    def _row_values(self, row: Dict[str, Any], aliases: List[str]) -> List[str]:
        for key in aliases:
            value = row.get(key)
            parts = _split_multi_value(value)
            if parts:
                return parts
        return []

    def _build_targets_from_task(self, task: Dict[str, Any]) -> List[Dict[str, Any]]:
        columns = {
            field_name: self._row_values(task, aliases)
            for field_name, aliases in self.TARGET_FIELD_ALIASES.items()
        }

        max_len = max((len(values) for values in columns.values()), default=0)
        targets: List[Dict[str, Any]] = []
        if max_len > 0:
            for idx in range(max_len):
                target: Dict[str, Any] = {}
                for field_name, values in columns.items():
                    if not values:
                        continue
                    value = values[idx] if idx < len(values) else values[-1]
                    if value:
                        target[field_name] = value

                if target:
                    target.setdefault("task_id", task.get("ID", ""))
                    targets.append(target)

        if targets:
            return targets

        # Fallback for older task exports where the related object only
        # appears inside the task name, e.g. "Installation MBA.2134".
        name_targets = _extract_name_targets(task.get("NAME"))
        for value in name_targets:
            targets.append({
                "task_id": task.get("ID", ""),
                "query": value,
                "label": value,
            })

        return targets

    def search_tasks(self, query: str, limit: int = 10) -> List[Dict[str, Any]]:
        if not self._tasks:
            return []

        query_norm = _norm(query)
        if not query_norm:
            return []

        scored: List[tuple[int, Dict[str, Any]]] = []
        for task in self._tasks:
            score = 0
            task_id = _norm(task.get("ID"))
            task_name = _norm(task.get("NAME"))
            task_desc = _norm(task.get("DESCRIPTION"))

            if task_id == query_norm:
                score += 100
            elif task_id.startswith(query_norm):
                score += 70
            elif query_norm in task_id:
                score += 55

            if task_name == query_norm:
                score += 45
            elif task_name.startswith(query_norm):
                score += 28
            elif query_norm in task_name:
                score += 20

            if task_desc and query_norm in task_desc:
                score += 10

            for field_name in self.SEARCH_FIELDS:
                if field_name in {"ID", "NAME", "DESCRIPTION"}:
                    continue
                value = _norm(task.get(field_name))
                if value and query_norm in value:
                    score += 8

            if score > 0:
                scored.append((score, task))

        scored.sort(key=lambda item: (-item[0], _norm(item[1].get("ID")), _norm(item[1].get("NAME"))))
        return [dict(task) for score, task in scored[: max(1, int(limit or 10))]]

    def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        if not task_id:
            return None
        return self._copy_task(self._tasks_by_id.get(_norm(task_id)))

    def get_task_targets(self, task_id: str) -> List[Dict[str, Any]]:
        task = self._tasks_by_id.get(_norm(task_id))
        if not task:
            return []
        return [dict(t) for t in self._build_targets_from_task(task)]

    def get_tasks_for_element(
        self,
        element_name: Optional[str] = None,
        document_number: Optional[str] = None,
        prim_name: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Search loaded tasks for any that refer to the given element.

        Matching prefers explicit target columns when present, but still falls
        back to matching the task NAME for backward compatibility with older CSVs.
        """
        if not self._tasks:
            return []

        element_query = _norm(element_name)
        document_query = _norm(document_number)
        prim_query = _norm(prim_name)

        if not any((element_query, document_query, prim_query)):
            return []

        matched: List[tuple[int, Dict[str, Any]]] = []
        for task in self._tasks:
            score = 0
            targets = self._build_targets_from_task(task)
            for target in targets:
                target_doc = _norm(target.get("document_number"))
                target_layout = _norm(target.get("layout_name"))
                target_element = _norm(target.get("element_layout_name"))
                target_prim = _norm(target.get("prim_name"))
                target_query = _norm(target.get("query"))

                if document_query and target_doc:
                    if document_query == target_doc:
                        score += 120
                    elif document_query in target_doc:
                        score += 70

                if element_query:
                    for value in (target_element, target_layout, target_query):
                        if not value:
                            continue
                        if element_query == value:
                            score += 90
                        elif element_query in value or value in element_query:
                            score += 50

                if prim_query:
                    if prim_query == target_prim:
                        score += 90
                    elif prim_query and target_prim and prim_query in target_prim:
                        score += 45

            # Backward-compatible fallback for older CSVs with only NAME.
            task_name = _norm(task.get("NAME"))
            if element_query and task_name and element_query in task_name:
                score += 15
            if prim_query and task_name and prim_query in task_name:
                score += 10

            if score > 0:
                matched.append((score, task))

        matched.sort(key=lambda item: (-item[0], _norm(item[1].get("ID")), _norm(item[1].get("NAME"))))
        return [dict(task) for score, task in matched]

    def get_stats(self) -> Dict[str, Any]:
        target_fields_present = sorted({
            key
            for task in self._tasks
            for key in task.keys()
            if key.startswith("TARGET_") or key in {"DOCUMENT_NUMBER", "LAYOUT_NAME", "ELEMENT_LAYOUT_NAME", "PRIM_NAME", "QUERY"}
        })
        return {
            "ready": self.is_ready(),
            "provider": "csv",
            "source": self._source_path or "",
            "tasks_total": len(self._tasks),
            "target_fields_present": target_fields_present,
        }

    def close(self) -> None:
        self._tasks = []
        self._tasks_by_id = {}
        self._source_path = None
