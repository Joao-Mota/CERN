from __future__ import annotations

import csv
from collections import defaultdict
from typing import Dict, List, Optional


def _norm(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    value = value.strip().upper()
    return value or None


class TaskCsvIndex:
    def __init__(self):
        self.tasks_by_id: Dict[str, dict] = {}
        self.tasks_by_layout_name: Dict[str, List[dict]] = defaultdict(list)

        self._stats = {
            "tasks_total": 0,
            "tasks_matched_via_task_name": 0,
            "tasks_unmatched": 0,
        }

    def clear_all(self) -> None:
        self.tasks_by_id.clear()
        self.tasks_by_layout_name.clear()
        self._stats = {
            "tasks_total": 0,
            "tasks_matched_via_task_name": 0,
            "tasks_unmatched": 0,
        }

    def clear_matches(self) -> None:
        self.tasks_by_layout_name.clear()
        self._stats["tasks_matched_via_task_name"] = 0
        self._stats["tasks_unmatched"] = 0

    def load_task_csv(self, task_csv_path: str) -> None:
        import carb
        carb.log_warn(f"[TASK CSV] loading task csv: {task_csv_path}")

        self.tasks_by_id.clear()

        with open(task_csv_path, newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            for row in reader:
                row_id = (row.get("ID") or "").strip()
                if row_id:
                    self.tasks_by_id[row_id] = row

        self._stats["tasks_total"] = len(self.tasks_by_id)
        carb.log_warn(f"[TASK CSV] loaded {len(self.tasks_by_id)} tasks")

    def rebuild_matches(self, known_layout_names: List[str]) -> None:
        import carb

        self.clear_matches()

        normalized_layouts = []
        seen = set()

        for name in known_layout_names:
            n = _norm(name)
            if n and n not in seen:
                normalized_layouts.append(n)
                seen.add(n)

        carb.log_warn(f"[TASK CSV] rebuilding matches using {len(normalized_layouts)} element layout names")

        for task_id, task_row in self.tasks_by_id.items():
            task_name = _norm(task_row.get("NAME")) or ""
            matched_any = False

            for layout_name in normalized_layouts:
                if layout_name in task_name:
                    enriched = dict(task_row)
                    enriched["_matched_layout_name"] = layout_name
                    enriched["_match_source"] = "task.name"
                    self.tasks_by_layout_name[layout_name].append(enriched)
                    matched_any = True

            if matched_any:
                self._stats["tasks_matched_via_task_name"] += 1
            else:
                self._stats["tasks_unmatched"] += 1

        carb.log_warn(
            f"[TASK CSV] matched={self._stats['tasks_matched_via_task_name']} "
            f"unmatched={self._stats['tasks_unmatched']}"
        )

    def get_tasks_for_layout_name(self, layout_name: Optional[str]) -> List[dict]:
        key = _norm(layout_name)
        if not key:
            return []
        return list(self.tasks_by_layout_name.get(key, []))

    def get_stats(self) -> dict:
        return dict(self._stats)
