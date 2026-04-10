from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

CATALOG_STATUS_CHANGED = "catalog_status_changed"
WORKSET_CHANGED = "workset_changed"
WORKSETS_CHANGED = "worksets_changed"
VIEW_STATE_CHANGED = "view_state_changed"
UNDO_REDO_CHANGED = "undo_redo_changed"
SEARCH_PERFORMED = "search_performed"
RESET = "reset"

Listener = Callable[[str, Dict[str, Any]], None]

@dataclass
class ActiveViewState:
    mode: str = "none" 
    label: str = ""
    root_path: Optional[str] = None
    focus_paths: List[str] = field(default_factory=list)
    affected_paths: List[str] = field(default_factory=list)
    source_query: Optional[str] = None

@dataclass
class UndoEntry:
    action: str
    label: str
    touched_paths: List[str] = field(default_factory=list)
    previous_visibility: Dict[str, Optional[str]] = field(default_factory=dict)
    new_visibility: Dict[str, Optional[str]] = field(default_factory=dict)
    previous_active_view: Optional[Dict[str, Any]] = None
    new_active_view: Optional[Dict[str, Any]] = None
    camera_pose_before: Optional[Dict[str, Any]] = None 
    camera_pose_after: Optional[Dict[str, Any]] = None

@dataclass
class OpsState:
    stage_id: Optional[str] = None
    catalog_status: Dict[str, Any] = field(default_factory=dict)
    catalog: Optional[Dict[str, Any]] = None
    active_view: ActiveViewState = field(default_factory=ActiveViewState)
    undo_stack: List[UndoEntry] = field(default_factory=list)
    redo_stack: List[UndoEntry] = field(default_factory=list)
    active_workset: Optional[Dict[str, Any]] = None
    worksets: List[Dict[str, Any]] = field(default_factory=list)


_STATE = OpsState()
_LISTENERS: List[Listener] = []

def get_state() -> OpsState:
    return _STATE

def subscribe(listener: Listener) -> None:
    if listener not in _LISTENERS:
        _LISTENERS.append(listener)

def unsubscribe(listener: Listener) -> None:
    if listener in _LISTENERS:
        _LISTENERS.remove(listener)

def emit(event_name: str, payload: Dict[str, Any] | None = None) -> None:
    payload = dict(payload or {})
    for fn in list(_LISTENERS):
        try:
            fn(event_name, payload)
        except Exception as e:
            print(f"[omni.cern.ops] listener error on {event_name}: {e}")

def active_view_to_dict(v: ActiveViewState) -> Dict[str, Any]:
    """Converts an ActiveViewState object to a dictionary."""
    return {
        "mode": v.mode,
        "label": v.label,
        "root_path": v.root_path,
        "focus_paths": list(v.focus_paths),
        "affected_paths": list(v.affected_paths),
        "source_query": v.source_query,
    }

def active_view_from_dict(data: Optional[Dict[str, Any]]) -> ActiveViewState:
    """Creates an ActiveViewState object from a dictionary."""
    data = dict(data or {})
    return ActiveViewState(
        mode=data.get("mode", "none"),
        label=data.get("label", ""),
        root_path=data.get("root_path"),
        focus_paths=list(data.get("focus_paths", []) or []),
        affected_paths=list(data.get("affected_paths", []) or []),
        source_query=data.get("source_query"),
    )
