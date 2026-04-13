"""
Public task data API.

All task-related access from the rest of the codebase goes through these
functions.  They delegate to whichever TaskProvider is currently active.

To switch from CSV to a database later, just change _create_provider()
to return a different implementation — nothing else needs to change.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from .task_provider import TaskProvider
from .task_csv_provider import TaskCsvProvider


# ---------------------------------------------------------------------------
# Active provider instance
# ---------------------------------------------------------------------------

_provider: Optional[TaskProvider] = None


def _get_provider() -> TaskProvider:
    """Get or create the active task provider."""
    global _provider
    if _provider is None:
        # Change this line to switch to a DB provider in the future:
        #   from .task_db_provider import TaskDbProvider
        #   _provider = TaskDbProvider()
        _provider = TaskCsvProvider()
    return _provider


# ---------------------------------------------------------------------------
# Public API — called by api.py, extension.py, infoWindow.py
# ---------------------------------------------------------------------------

def load_task_csv_data(task_csv_path: str) -> None:
    """Load task data from a CSV file.  Called at extension startup."""
    provider = _get_provider()
    provider.load(task_csv_path)


def load_task_data(task_source: str) -> None:
    """Generic alias for loading task data from the active provider."""
    load_task_csv_data(task_source)


def clear_task_csv_data() -> None:
    """Clear all task data and reset the provider."""
    global _provider
    if _provider is not None:
        _provider.close()
    _provider = None


def clear_task_data() -> None:
    """Generic alias for clearing the active task provider."""
    clear_task_csv_data()


def task_csv_data_ready() -> bool:
    """Return True if task data is loaded and queryable."""
    return _provider is not None and _provider.is_ready()


def task_data_ready() -> bool:
    """Generic alias for checking task-provider readiness."""
    return task_csv_data_ready()


def get_task_csv_data_stats() -> Dict[str, Any]:
    """Return stats about the loaded task data."""
    if _provider is None:
        return {"ready": False, "tasks_total": 0}
    return _provider.get_stats()


def get_task_data_stats() -> Dict[str, Any]:
    """Generic alias for task-provider stats."""
    return get_task_csv_data_stats()


def search_tasks(query: str, limit: int = 10) -> List[Dict[str, Any]]:
    """Search tasks using the active provider."""
    if _provider is None or not _provider.is_ready():
        return []
    return _provider.search_tasks(query, limit=limit)


def get_task(task_id: str) -> Optional[Dict[str, Any]]:
    """Return one task by stable ID."""
    if _provider is None or not _provider.is_ready():
        return None
    return _provider.get_task(task_id)


def get_task_targets(task_id: str) -> List[Dict[str, Any]]:
    """Return scene target descriptors for a task."""
    if _provider is None or not _provider.is_ready():
        return []
    return _provider.get_task_targets(task_id)


def get_tasks_for_layout_name(layout_name: Optional[str]) -> List[Dict[str, Any]]:
    """
    Get tasks for an element identified by layout name.

    This is the main query used by the info window when an object is
    selected.  It passes the element_layout_name from the catalog.

    For backward compatibility, this function name mentions "layout_name",
    but the provider will search across multiple fields.
    """
    if _provider is None or not _provider.is_ready():
        return []
    return _provider.get_tasks_for_element(element_name=layout_name)


def get_tasks_for_element(
    element_name: Optional[str] = None,
    document_number: Optional[str] = None,
    prim_name: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Get tasks for an element using multiple identifiers.

    This is the richer query interface — pass whatever identifiers you
    have and the provider will try all of them.
    """
    if _provider is None or not _provider.is_ready():
        return []
    return _provider.get_tasks_for_element(
        element_name=element_name,
        document_number=document_number,
        prim_name=prim_name,
    )


def rebuild_task_csv_matches_for_stage() -> None:
    """
    Legacy compatibility — previously this rebuilt a batch match index.
    With the new on-demand query approach, this is a no-op.
    The provider searches on demand when get_tasks_for_* is called.
    """
    pass


def rebuild_task_matches_for_stage() -> None:
    """Generic alias for stage/task match refresh."""
    rebuild_task_csv_matches_for_stage()

