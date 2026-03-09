from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

# ---- Events ----
CATALOG_STATUS_CHANGED = "catalog_status_changed"
WORKSET_CHANGED = "workset_changed"
WORKSETS_CHANGED = "worksets_changed"
VIEW_STATE_CHANGED = "view_state_changed"
UNDO_REDO_CHANGED = "undo_redo_changed"
RESET = "reset"
ASSISTANT_MODE_CHANGED = "cern.assistant_mode.changed"

Listener = Callable[[str, Dict[str, Any]], None]


@dataclass
class ActiveViewState:
    mode: str = "none"  # none | ghost_except | hide_except
    label: str = ""
    root_path: str = "/Root/World"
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


@dataclass
class OpsState:
    stage_id: Optional[str] = None

    catalog_status: Dict[str, Any] = field(default_factory=dict)
    catalog: Optional[Dict[str, Any]] = None

    assistant_mode: bool = False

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


def get_assistant_mode() -> bool:
    return bool(get_state().assistant_mode)


def set_assistant_mode(enabled: bool, emit_event: bool = True):
    st = get_state()
    st.assistant_mode = bool(enabled)
    if emit_event:
        emit(ASSISTANT_MODE_CHANGED, {"enabled": st.assistant_mode})


def active_view_to_dict(v: ActiveViewState) -> Dict[str, Any]:
    return {
        "mode": v.mode,
        "label": v.label,
        "root_path": v.root_path,
        "focus_paths": list(v.focus_paths),
        "affected_paths": list(v.affected_paths),
        "source_query": v.source_query,
    }


def active_view_from_dict(data: Optional[Dict[str, Any]]) -> ActiveViewState:
    data = dict(data or {})
    return ActiveViewState(
        mode=data.get("mode", "none"),
        label=data.get("label", ""),
        root_path=data.get("root_path", "/Root/World"),
        focus_paths=list(data.get("focus_paths", []) or []),
        affected_paths=list(data.get("affected_paths", []) or []),
        source_query=data.get("source_query"),
    )
