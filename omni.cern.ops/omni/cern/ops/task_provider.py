"""
Abstract task provider interface.

All task data access in the prototype goes through this interface.
The active provider can be a CSV file (current) or a database connection
(future) — the rest of the code doesn't need to know which.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional


class TaskProvider(ABC):
    """
    Base interface for task data providers.

    Implementations must support:
      - loading/connecting to a data source
      - finding tasks by free text or exact ID
      - exposing scene-target identifiers for a task
      - querying tasks related to a scene element
      - basic status/stats reporting
    """

    @abstractmethod
    def load(self, source: str, **kwargs) -> None:
        """
        Connect to or load the data source.

        For CSV: source is a file path.
        For DB:  source is a connection string or URL.
        """
        ...

    @abstractmethod
    def is_ready(self) -> bool:
        """Return True if the provider has data and can answer queries."""
        ...

    @abstractmethod
    def search_tasks(self, query: str, limit: int = 10) -> List[Dict[str, Any]]:
        """Search tasks by ID, name, description, or target metadata."""
        ...

    @abstractmethod
    def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        """Return one exact task by stable ID, or None if missing."""
        ...

    @abstractmethod
    def get_task_targets(self, task_id: str) -> List[Dict[str, Any]]:
        """
        Return one or more scene target descriptors for the given task.

        Each target dict may include keys such as:
          - document_number
          - layout_name
          - element_layout_name
          - prim_path
          - prim_name
          - query
          - label

        The ops layer can then resolve those identifiers into real USD prim paths.
        """
        ...

    @abstractmethod
    def get_tasks_for_element(
        self,
        element_name: Optional[str] = None,
        document_number: Optional[str] = None,
        prim_name: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Return tasks related to a scene element.

        The provider should try to match against any of the given
        identifiers. At least one should be non-None.
        """
        ...

    @abstractmethod
    def get_stats(self) -> Dict[str, Any]:
        """Return basic stats about the loaded data."""
        ...

    def close(self) -> None:
        """Clean up resources. Optional — not all providers need this."""
        pass
