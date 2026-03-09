from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any, Dict, Optional

import omni.usd

from . import state as ops_state
from .paths import current_worksets_path
from .scene import ghost_except, hide_except


def get_stage():
    ctx = omni.usd.get_context()
    return ctx.get_stage()


def _atomic_save(path: str, data: Dict[str, Any]) -> None:
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    import os
    os.replace(tmp, path)


def _load_worksets_file(stage) -> Dict[str, Any]:
    path = current_worksets_path(stage)
    import os
    if not os.path.exists(path):
        return {"worksets": []}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return {"worksets": []}
        if "worksets" not in data or not isinstance(data["worksets"], list):
            data["worksets"] = []
        return data
    except Exception:
        return {"worksets": []}


def _save_worksets_file(stage, data: Dict[str, Any]) -> str:
    path = current_worksets_path(stage)
    _atomic_save(path, data)
    return path


def list_worksets() -> Dict[str, Any]:
    stage = get_stage()
    if stage is None:
        return {"ok": False, "error": "no_stage", "worksets": []}

    data = _load_worksets_file(stage)
    worksets = list(data.get("worksets", []))

    st = ops_state.get_state()
    st.worksets = worksets
    ops_state.emit(
        ops_state.WORKSETS_CHANGED,
        {"count": len(worksets), "worksets": worksets},
    )

    return {"ok": True, "count": len(worksets), "worksets": worksets}


def save_workset(
    name: str,
    description: str = "",
    source_query: Optional[str] = None,
) -> Dict[str, Any]:
    stage = get_stage()
    if stage is None:
        return {"ok": False, "error": "no_stage"}

    st = ops_state.get_state()
    active_view = ops_state.active_view_to_dict(st.active_view)

    if active_view.get("mode") == "none":
        return {"ok": False, "error": "no_active_view"}

    data = _load_worksets_file(stage)
    worksets = list(data.get("worksets", []))

    now = datetime.now().isoformat(timespec="seconds")
    workset = {
        "id": f"ws_{uuid.uuid4().hex[:10]}",
        "name": name.strip(),
        "description": description.strip(),
        "stage_id": stage.GetRootLayer().identifier,
        "mode": active_view.get("mode", "none"),
        "label": active_view.get("label", ""),
        "root_path": active_view.get("root_path", "/Root/World"),
        "focus_paths": list(active_view.get("focus_paths", []) or []),
        "affected_paths": list(active_view.get("affected_paths", []) or []),
        "source_query": source_query if source_query is not None else active_view.get("source_query"),
        "created_at": now,
        "updated_at": now,
    }

    worksets.append(workset)
    data["worksets"] = worksets
    path = _save_worksets_file(stage, data)

    st.worksets = worksets
    st.active_workset = workset

    ops_state.emit(ops_state.WORKSETS_CHANGED, {"count": len(worksets), "worksets": worksets})
    ops_state.emit(ops_state.WORKSET_CHANGED, {"active_workset": workset})

    return {
        "ok": True,
        "path": path,
        "workset": workset,
        "count": len(worksets),
    }


def load_workset(workset_id: str) -> Dict[str, Any]:
    stage = get_stage()
    if stage is None:
        return {"ok": False, "error": "no_stage"}

    data = _load_worksets_file(stage)
    worksets = list(data.get("worksets", []))
    target = next((w for w in worksets if w.get("id") == workset_id), None)
    if not target:
        return {"ok": False, "error": "workset_not_found"}

    mode = target.get("mode", "none")
    focus_paths = list(target.get("focus_paths", []) or [])
    root_path = target.get("root_path", "/Root/World")
    source_query = target.get("source_query")

    if mode == "ghost_except":
        result = ghost_except(
            keep_paths=focus_paths,
            root_path=root_path,
            source_query=source_query,
        )
    elif mode == "hide_except":
        result = hide_except(
            keep_paths=focus_paths,
            root_path=root_path,
            source_query=source_query,
        )
    else:
        return {"ok": False, "error": f"unsupported_workset_mode: {mode}"}

    if result.get("ok"):
        st = ops_state.get_state()
        st.active_workset = target
        ops_state.emit(ops_state.WORKSET_CHANGED, {"active_workset": target})

    return {
        "ok": result.get("ok", False),
        "workset": target,
        "result": result,
        "affected_paths": result.get("affected_paths", []),
        "undo_hint": result.get("undo_hint", "Use cern.scene.undo or cern.scene.reset_view."),
        "error": result.get("error"),
    }


def delete_workset(workset_id: str) -> Dict[str, Any]:
    stage = get_stage()
    if stage is None:
        return {"ok": False, "error": "no_stage"}

    data = _load_worksets_file(stage)
    worksets = list(data.get("worksets", []))
    before = len(worksets)
    kept = [w for w in worksets if w.get("id") != workset_id]

    if len(kept) == before:
        return {"ok": False, "error": "workset_not_found"}

    data["worksets"] = kept
    path = _save_worksets_file(stage, data)

    st = ops_state.get_state()
    st.worksets = kept
    if st.active_workset and st.active_workset.get("id") == workset_id:
        st.active_workset = None
        ops_state.emit(ops_state.WORKSET_CHANGED, {"active_workset": None})

    ops_state.emit(ops_state.WORKSETS_CHANGED, {"count": len(kept), "worksets": kept})

    return {"ok": True, "path": path, "count": len(kept)}
