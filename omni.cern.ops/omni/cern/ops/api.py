from __future__ import annotations

from typing import Any, Dict, Optional, List

import omni.usd
import carb.settings

from .catalog.builder import build_catalog_from_stage

try:
    from .catalog.builder import SEARCHABLE_TEXT_FIELDS
except Exception:
    SEARCHABLE_TEXT_FIELDS = ["display_name", "description_inst", "description_ref"]

from .catalog.io import load_catalog_json, save_catalog_json
from .usd.extract import tokenize
from . import state as ops_state
from .paths import current_catalog_path, snapshot_catalog_path
from .scene import (
    select_prim_paths,
    ghost_except,
    hide_except,
    reset_view,
    scene_undo,
    scene_redo,
    focus_on,
    set_camera_animation_enabled,
    get_camera_animation_enabled,
)
from .worksets import (
    list_worksets,
    save_workset,
    load_workset,
    delete_workset,
)

SETTINGS_PREFIX = "/omni/cern/ops"

_CATALOG_CACHE: Dict[str, Any] = {"path": None, "data": None}


def get_stage():
    ctx = omni.usd.get_context()
    return ctx.get_stage() if ctx else None


def get_current_selection_paths() -> List[str]:
    ctx = omni.usd.get_context()
    stage = ctx.get_stage() if ctx else None
    if stage is None or ctx is None:
        return []

    try:
        selection = ctx.get_selection()
        if selection is None:
            return []
        raw_paths = selection.get_selected_prim_paths() or []
    except Exception:
        return []

    valid: List[str] = []
    for path in raw_paths:
        try:
            prim = stage.GetPrimAtPath(path)
            if prim and prim.IsValid():
                valid.append(path)
        except Exception:
            pass
    return valid


def get_current_selection_parent_paths() -> List[str]:
    ctx = omni.usd.get_context()
    stage = ctx.get_stage() if ctx else None
    if stage is None or ctx is None:
        return []

    selected_paths = get_current_selection_paths()
    if not selected_paths:
        return []

    parent_paths: List[str] = []
    seen = set()

    for path in selected_paths:
        try:
            prim = stage.GetPrimAtPath(path)
            if not prim or not prim.IsValid():
                continue

            parent = prim.GetParent()
            if not parent or not parent.IsValid():
                continue

            parent_path = str(parent.GetPath())
            if not parent_path or parent_path == "/":
                continue

            if parent_path not in seen:
                seen.add(parent_path)
                parent_paths.append(parent_path)
        except Exception:
            pass

    return parent_paths


# ------------------------------
# Catalog API
# ------------------------------

def clear_catalog_cache() -> None:
    _CATALOG_CACHE.update({"path": None, "data": None})


def get_catalog_status() -> Dict[str, Any]:
    stage = get_stage()
    if stage is None:
        return {"loaded": False, "reason": "no_stage"}

    path = current_catalog_path(stage)
    import os
    if not os.path.exists(path):
        return {"loaded": False, "path": path, "reason": "missing"}

    try:
        _ = load_catalog_json(path)
        return {"loaded": True, "path": path, "reason": "ok"}
    except Exception as e:
        return {"loaded": False, "path": path, "reason": f"error: {e}"}


def load_catalog_for_stage() -> Optional[Dict[str, Any]]:
    stage = get_stage()
    if stage is None:
        return None

    path = current_catalog_path(stage)
    if _CATALOG_CACHE.get("data") is not None and _CATALOG_CACHE.get("path") == path:
        return _CATALOG_CACHE.get("data")

    import os
    if not os.path.exists(path):
        return None

    try:
        data = load_catalog_json(path)
        _CATALOG_CACHE.update({"path": path, "data": data})
        return data
    except Exception:
        return None


def rebuild_catalog_for_stage(build_mode: Optional[str] = None) -> Dict[str, Any]:
    stage = get_stage()
    if stage is None:
        raise RuntimeError("No USD stage loaded.")

    s = carb.settings.get_settings()
    enabled = s.get(f"{SETTINGS_PREFIX}/catalog/enabled")
    if enabled is False:
        raise RuntimeError("Catalog is disabled via settings.")

    if build_mode is None:
        build_mode = s.get(f"{SETTINGS_PREFIX}/catalog/build_mode") or "loaded_only"

    index_xforms_only = bool(s.get(f"{SETTINGS_PREFIX}/catalog/index_xforms_only"))

    catalog = build_catalog_from_stage(
        stage=stage,
        build_mode=build_mode,
        index_xforms_only=index_xforms_only,
    )

    current_path = current_catalog_path(stage)
    save_catalog_json(f"{current_path}.tmp", catalog)
    import os
    os.replace(f"{current_path}.tmp", current_path)

    snap_path = snapshot_catalog_path(stage)
    try:
        save_catalog_json(snap_path, catalog)
    except Exception as e:
        print(f"[omni.cern.ops] Warning: failed to save snapshot catalog: {e}")

    _CATALOG_CACHE.update({"path": current_path, "data": catalog})

    print(f"[omni.cern.ops] Catalog saved (current):  {current_path}")
    print(f"[omni.cern.ops] Catalog saved (snapshot): {snap_path}")
    print(f"[omni.cern.ops] Items indexed: {len(catalog.get('items', []))}")

    return catalog


def refresh_catalog_state(emit_event: bool = True) -> Dict[str, Any]:
    stage = get_stage()
    st = get_catalog_status()
    cat = load_catalog_for_stage()

    s = ops_state.get_state()
    s.stage_id = stage.GetRootLayer().identifier if stage else None
    s.catalog_status = st
    s.catalog = cat

    if emit_event:
        ops_state.emit(
            ops_state.CATALOG_STATUS_CHANGED,
            {"status": st, "has_catalog": bool(cat), "stage_id": s.stage_id},
        )

    return st


# ------------------------------
# Resolver helpers
# ------------------------------

def resolve_design_id(design_id: str) -> Dict[str, Any]:
    cat = load_catalog_for_stage()
    if not cat:
        return {
            "ok": False,
            "error": "no_catalog",
            "design_id": design_id,
            "count": 0,
            "prim_paths": [],
        }

    idxs = cat.get("index", {}).get("by_design_id", {}).get(design_id, [])
    prim_paths = [cat["items"][i]["prim_path"] for i in idxs]

    return {
        "ok": True,
        "resolver": "design_id",
        "query_value": design_id,
        "count": len(prim_paths),
        "prim_paths": prim_paths,
        "requires_clarification": False,
        "can_select": len(prim_paths) > 0,
        "recommended_action": "select_resolved_paths" if prim_paths else "report_not_found",
        "undo_hint": "Selection is non-destructive." if prim_paths else "",
    }


def resolve_instance_id(instance_id: str) -> Dict[str, Any]:
    cat = load_catalog_for_stage()
    if not cat:
        return {
            "ok": False,
            "error": "no_catalog",
            "instance_id": instance_id,
            "count": 0,
            "prim_paths": [],
        }

    idxs = cat.get("index", {}).get("by_instance_id", {}).get(instance_id, [])
    prim_paths = [cat["items"][i]["prim_path"] for i in idxs]

    return {
        "ok": True,
        "resolver": "instance_id",
        "query_value": instance_id,
        "count": len(prim_paths),
        "prim_paths": prim_paths,
        "requires_clarification": False,
        "can_select": len(prim_paths) > 0,
        "recommended_action": "select_resolved_paths" if prim_paths else "report_not_found",
        "undo_hint": "Selection is non-destructive." if prim_paths else "",
    }


def resolve_occurrence_id(occurrence_id: str) -> Dict[str, Any]:
    cat = load_catalog_for_stage()
    if not cat:
        return {
            "ok": False,
            "error": "no_catalog",
            "occurrence_id": occurrence_id,
            "count": 0,
            "prim_paths": [],
        }

    idxs = cat.get("index", {}).get("by_occurrence_id", {}).get(occurrence_id, [])
    prim_paths = [cat["items"][i]["prim_path"] for i in idxs]

    return {
        "ok": True,
        "resolver": "occurrence_id",
        "query_value": occurrence_id,
        "count": len(prim_paths),
        "prim_paths": prim_paths,
        "requires_clarification": False,
        "can_select": len(prim_paths) > 0,
        "recommended_action": "select_resolved_paths" if prim_paths else "report_not_found",
        "undo_hint": "Selection is non-destructive." if prim_paths else "",
    }


# ------------------------------
# Search
# ------------------------------

def search_text(query: str, max_results: int = 20) -> Dict[str, Any]:
    cat = load_catalog_for_stage()
    if not cat:
        return {"ok": False, "error": "no_catalog", "results": []}

    q_tokens = set(tokenize(query))
    if not q_tokens:
        return {"ok": False, "error": "empty_query", "results": []}

    items = cat.get("items", [])

    scored = []
    for item in items:
        item_tokens = set(item.get("tokens", []))

        searchable_text = " ".join(
            v for f in SEARCHABLE_TEXT_FIELDS
            if (v := (item.get(f) or "").lower())
        )

        overlap = len(q_tokens & item_tokens)
        bonus = sum(1 for t in q_tokens if t in searchable_text)
        score = overlap + bonus

        if score > 0:
            scored.append((score, item))

    scored.sort(key=lambda x: -x[0])

    top_scored = scored[:max_results]
    results = [
        {
            "prim_path": i["prim_path"],
            "score": s,
            **{f: i.get(f) for f in SEARCHABLE_TEXT_FIELDS},
            "design_id": i.get("design_id"),
            "instance_id": i.get("instance_id"),
            "occurrence_id": i.get("occurrence_id"),
        }
        for s, i in top_scored
    ]

    grouped: Dict[str, Dict[str, Any]] = {}

    for s, item in top_scored:
        label = (
            item.get("display_name")
            or item.get("design_id")
            or item.get("instance_id")
            or item.get("occurrence_id")
            or "Unnamed"
        )

        group = grouped.setdefault(
            label,
            {
                "label": label,
                "count": 0,
                "top_score": s,
                "prim_paths": [],
                "design_ids": set(),
                "instance_ids": set(),
                "occurrence_ids": set(),
            },
        )

        group["count"] += 1
        group["top_score"] = max(group["top_score"], s)
        if len(group["prim_paths"]) < 5:
            group["prim_paths"].append(item["prim_path"])

        if item.get("design_id"):
            group["design_ids"].add(item["design_id"])
        if item.get("instance_id"):
            group["instance_ids"].add(item["instance_id"])
        if item.get("occurrence_id"):
            group["occurrence_ids"].add(item["occurrence_id"])

    candidate_groups = []
    for g in grouped.values():
        candidate_groups.append(
            {
                "label": g["label"],
                "count": g["count"],
                "top_score": g["top_score"],
                "top_paths": g["prim_paths"],
                "design_ids": sorted(g["design_ids"])[:5],
                "instance_ids": sorted(g["instance_ids"])[:5],
                "occurrence_ids": sorted(g["occurrence_ids"])[:5],
            }
        )

    candidate_groups.sort(key=lambda x: (-x["top_score"], -x["count"], x["label"]))

    requires_clarification = False
    clarification_prompt = None
    recommended_action = "select_or_apply"

    if not results:
        recommended_action = "none"

    elif len(candidate_groups) > 1:
        top_score = candidate_groups[0]["top_score"]
        second_score = candidate_groups[1]["top_score"]
        score_gap = top_score - second_score
        if score_gap <= 1:
            requires_clarification = True
            recommended_action = "ask_clarification"
            group_names = [g["label"] for g in candidate_groups[:5]]
            clarification_prompt = (
                f"Multiple distinct matches for '{query}': {', '.join(group_names)}. "
                f"Ask the user which one they mean."
            )

    if recommended_action == "select_or_apply" and len(results) > 15:
        recommended_action = "narrow_or_confirm"

    return {
        "ok": True,
        "query": query,
        "count": len(results),
        "results": results,
        "requires_clarification": requires_clarification,
        "clarification_prompt": clarification_prompt,
        "candidate_groups": candidate_groups[:8],
        "recommended_action": recommended_action,
    }


# ------------------------------
# Tool facade for ChatUSDModel
# ------------------------------

def set_camera_anim_enabled(enabled: bool) -> None:
    set_camera_animation_enabled(enabled)


def get_camera_anim_enabled() -> bool:
    return get_camera_animation_enabled()


class CernOpsAPI:
    """
    Deterministic operator façade exposed to the ChatUSD agent.
    """

    def __init__(self):
        self._tools = {
            "cern.catalog.status": self.catalog_status,
            "cern.catalog.refresh": self.catalog_refresh,
            "cern.catalog.rebuild": self.catalog_rebuild,
            "cern.resolve.design_id": self.resolve_design_id,
            "cern.resolve.instance_id": self.resolve_instance_id,
            "cern.resolve.occurrence_id": self.resolve_occurrence_id,
            "cern.scene.select": self.scene_select,
            "cern.selection.get_current": self.selection_get_current,
            "cern.selection.get_parent_paths": self.selection_get_parent_paths,
            "cern.scene.ghost_except": self.scene_ghost_except,
            "cern.scene.hide_except": self.scene_hide_except,
            "cern.scene.ghost_except_selected": self.scene_ghost_except_selected,
            "cern.scene.hide_except_selected": self.scene_hide_except_selected,
            "cern.scene.ghost_except_parent_of_selected": self.scene_ghost_except_parent_of_selected,
            "cern.scene.hide_except_parent_of_selected": self.scene_hide_except_parent_of_selected,
            "cern.scene.reset_view": self.scene_reset_view,
            "cern.scene.undo": self.scene_undo,
            "cern.scene.redo": self.scene_redo,
            "cern.scene.focus_on": self.scene_focus_on,
            "cern.scene.focus_selected": self.scene_focus_selected,
            "cern.search.text": self.scene_search_text,
            "cern.workset.save": self.workset_save,
            "cern.workset.list": self.workset_list,
            "cern.workset.load": self.workset_load,
            "cern.workset.delete": self.workset_delete,
        }

        self._tool_specs: List[Dict[str, Any]] = [
            {
                "type": "function",
                "function": {
                    "name": "cern.catalog.status",
                    "description": (
                        "Get the catalog status for the current stage. "
                        "Use for questions like 'what is the catalog status', "
                        "'is the catalog loaded', 'check the catalog', or "
                        "'do we have a catalog for this scene'. "
                        "This is informational only and does not change the scene."
                    ),
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "cern.catalog.refresh",
                    "description": (
                        "Reload catalog state for the current stage after clearing cache. "
                        "Use when the user wants to reload or refresh the current catalog state. "
                        "This does not rebuild the catalog from the USD scene."
                    ),
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "cern.catalog.rebuild",
                    "description": (
                        "Rebuild the sidecar catalog from the current USD stage. "
                        "Use when the user asks to rebuild, regenerate, or recreate the catalog, "
                        "especially if it is missing or stale."
                    ),
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "cern.resolve.design_id",
                    "description": (
                        "Resolve an exact design_id into matching USD prim paths. "
                        "Use when the user provides a specific design identifier and wants the matching objects."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {"design_id": {"type": "string"}},
                        "required": ["design_id"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "cern.resolve.instance_id",
                    "description": (
                        "Resolve an exact instance_id into matching USD prim paths. "
                        "Use when the user provides a specific instance identifier."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {"instance_id": {"type": "string"}},
                        "required": ["instance_id"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "cern.resolve.occurrence_id",
                    "description": (
                        "Resolve an exact occurrence_id into matching USD prim paths. "
                        "Use when the user provides a specific occurrence identifier."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {"occurrence_id": {"type": "string"}},
                        "required": ["occurrence_id"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "cern.search.text",
                    "description": (
                        "Search the catalog by natural-language text and return ranked matching objects. "
                        "Use for requests like 'find', 'search', 'locate', or 'look for' objects when the user "
                        "does not provide an exact ID. "
                        "Use this before applying scene actions when the target set must first be identified."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {"type": "string"},
                            "max_results": {"type": "integer", "default": 20},
                        },
                        "required": ["query"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "cern.scene.select",
                    "description": (
                        "Select the given USD prim paths in the scene. "
                        "Use when the user says things like 'select these', 'select the results', "
                        "'highlight by selection', or wants the matched objects selected without changing visibility."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "prim_paths": {"type": "array", "items": {"type": "string"}},
                            "replace": {"type": "boolean", "default": True},
                        },
                        "required": ["prim_paths"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "cern.selection.get_current",
                    "description": (
                        "Return the current viewport selection as real USD prim paths. "
                        "Use when the user refers to 'the selected', 'current selection', "
                        "'what I selected', or similar wording."
                    ),
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "cern.selection.get_parent_paths",
                    "description": (
                        "Return the parent prim paths of the current viewport selection. "
                        "Use when the user refers to the parent assembly, containing assembly, "
                        "or parent of what is currently selected."
                    ),
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "cern.scene.ghost_except",
                    "description": (
                        "Focus on the target objects while suppressing surrounding non-target sibling subtrees. "
                        "Use when the user wants to focus on results but keep contextual workflow, for example "
                        "'focus on these', 'keep these visible and reduce the rest', 'ghost others', "
                        "'preserve context', or similar phrasing. "
                        "Prefer this over hide_except when the user does not explicitly ask to isolate or show only. "
                        "REQUIRED: keep_paths must be resolved USD prim path strings like '/Root/World/MyPrim'. "
                        "If you only have a design_id/instance_id/occurrence_id, call cern.resolve.design_id first "
                        "to get prim paths, then pass those paths here. Never pass IDs or function descriptors."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "keep_paths": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "Resolved USD prim paths e.g. ['/Root/World/Foo']. Not design IDs.",
                            },
                            "ghost_opacity": {"type": "number", "default": 0.08},
                            "root_path": {"type": "string", "default": "/Root/World"},
                            "source_query": {"type": "string"},
                        },
                        "required": ["keep_paths"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "cern.scene.hide_except",
                    "description": (
                        "Show only the target objects by hiding non-target sibling subtrees under the relevant root. "
                        "Use when the user explicitly wants isolation or stronger context removal, such as "
                        "'show only', 'isolate', 'hide everything else', 'only keep these visible', "
                        "or 'show just these'. "
                        "This is a stronger action than ghost_except. "
                        "REQUIRED: keep_paths must be resolved USD prim path strings like '/Root/World/MyPrim'. "
                        "If you only have a design_id/instance_id/occurrence_id, call cern.resolve.design_id first "
                        "to get prim paths, then pass those paths here. Never pass IDs or function descriptors."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "keep_paths": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "Resolved USD prim paths e.g. ['/Root/World/Foo']. Not design IDs.",
                            },
                            "root_path": {"type": "string", "default": "/Root/World"},
                            "source_query": {"type": "string"},
                        },
                        "required": ["keep_paths"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "cern.scene.ghost_except_selected",
                    "description": (
                        "Focus on the current viewport selection while preserving context by ghosting everything else. "
                        "Use when the user says 'ghost everything except the selected' or similar wording."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "ghost_opacity": {"type": "number", "default": 0.08},
                            "root_path": {"type": "string", "default": "/Root/World"},
                            "source_query": {"type": "string"},
                        },
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "cern.scene.hide_except_selected",
                    "description": (
                        "Hide everything except the current viewport selection. "
                        "Use when the user says 'hide everything except the selected', 'show only the selected', "
                        "or similar wording."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "root_path": {"type": "string", "default": "/Root/World"},
                            "source_query": {"type": "string"},
                        },
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "cern.scene.ghost_except_parent_of_selected",
                    "description": (
                        "Ghost everything except the parent assemblies of the current selection. "
                        "Use for requests like 'ghost everything except its parent assembly'."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "ghost_opacity": {"type": "number", "default": 0.08},
                            "root_path": {"type": "string", "default": "/Root/World"},
                            "source_query": {"type": "string"},
                        },
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "cern.scene.hide_except_parent_of_selected",
                    "description": (
                        "Hide everything except the parent assemblies of the current selection. "
                        "Use for requests like 'hide everything except its parent assembly' or "
                        "'show only the parent assembly of the selected object'."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "root_path": {"type": "string", "default": "/Root/World"},
                            "source_query": {"type": "string"},
                        },
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "cern.scene.reset_view",
                    "description": (
                        "Reset the current reversible view state and return to the baseline scene view. "
                        "Use for requests like 'reset the view', 'go back', 'restore the scene', "
                        "'show everything again', or 'clear the current visibility state'."
                    ),
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "cern.scene.undo",
                    "description": (
                        "Undo the last reversible scene visibility operation. "
                        "Use when the user says 'undo' or wants to revert the previous scene action."
                    ),
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "cern.scene.redo",
                    "description": (
                        "Redo the last undone reversible scene visibility operation. "
                        "Use when the user says 'redo' or wants to reapply the last reverted scene action."
                    ),
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "cern.scene.focus_on",
                    "description": (
                        "Frame the viewport camera smoothly on the given prim paths. "
                        "Use when the user says 'zoom to', 'focus on', 'look at', 'fly to', "
                        "'center on', or 'show me' a specific element. "
                        "Call cern.resolve.design_id first if you only have a design_id. "
                        "Camera is released after framing so the user can move freely."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "prim_paths": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "Resolved USD prim paths to frame the camera on.",
                            },
                        },
                        "required": ["prim_paths"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "cern.scene.focus_selected",
                    "description": (
                        "Frame the viewport camera on the current selection. "
                        "Use when the user says 'zoom into the selected' or 'focus on what I selected'."
                    ),
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "cern.workset.save",
                    "description": (
                        "Save the current active reversible view state as a named workset. "
                        "Use when the user says 'save this', 'save this view', 'keep this setup', "
                        "'store this result', or wants to reuse the current scene state later."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "description": {"type": "string", "default": ""},
                            "source_query": {"type": "string"},
                        },
                        "required": ["name"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "cern.workset.list",
                    "description": (
                        "List the saved worksets for the current stage. "
                        "Use when the user asks what saved worksets exist."
                    ),
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "cern.workset.load",
                    "description": (
                        "Load and apply a saved workset by id. "
                        "Use when the user wants to restore a previously saved workset or saved view."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {"workset_id": {"type": "string"}},
                        "required": ["workset_id"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "cern.workset.delete",
                    "description": (
                        "Delete a saved workset by id. "
                        "Use only when the user explicitly wants to remove a saved workset."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {"workset_id": {"type": "string"}},
                        "required": ["workset_id"],
                    },
                },
            },
        ]

    def list_tools(self) -> List[str]:
        return sorted(self._tools.keys())

    def call(self, tool_name: str, **kwargs) -> Dict[str, Any]:
        fn = self._tools.get(tool_name)
        if not fn:
            return {"ok": False, "error": f"Unknown tool '{tool_name}'", "available": self.list_tools()}
        try:
            return {"ok": True, "result": fn(**kwargs)}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def tool_specs(self) -> List[Dict[str, Any]]:
        return list(self._tool_specs)

    def can_handle(self, name: str) -> bool:
        return name in self._tools

    def dispatch(self, name: str, arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        raw = self.call(name, **(arguments or {}))
        return self._normalize_tool_result(name, raw)

    _RESOLVER_TOOLS = frozenset({
        "cern.resolve.design_id",
        "cern.resolve.instance_id",
        "cern.resolve.occurrence_id",
    })

    def _normalize_tool_result(self, name: str, raw: Dict[str, Any]) -> Dict[str, Any]:
        if not raw.get("ok", False):
            return {
                "ok": False,
                "affected_paths": [],
                "warnings": [raw.get("error", "unknown_error")],
                "undo_hint": "No changes were applied.",
                "recommended_action": None,
                "requires_clarification": False,
            }

        result = raw.get("result")

        if isinstance(result, dict):
            affected_paths = result.get("affected_paths")
            if affected_paths is None:
                affected_paths = result.get("prim_paths", [])
            affected_paths = affected_paths or []

            normalized = {
                "ok": bool(result.get("ok", True)),
                "affected_paths": affected_paths,
                "warnings": result.get("warnings", []),
                "undo_hint": result.get("undo_hint") or result.get("undo") or "",
                "recommended_action": result.get("recommended_action"),
                "requires_clarification": bool(result.get("requires_clarification", False)),
                "can_select": bool(result.get("can_select", False)),
            }

            if name in self._RESOLVER_TOOLS:
                count = len(affected_paths)
                if count > 0 and not normalized["requires_clarification"]:
                    normalized["next_step"] = (
                        f"Call cern.scene.select with prim_paths=affected_paths ({count} path(s))."
                    )
                elif count == 0:
                    normalized["next_step"] = "No paths found. Report to user."
                return normalized

            normalized["meta"] = {
                k: v
                for k, v in result.items()
                if k not in (
                    "ok", "affected_paths", "prim_paths", "warnings",
                    "undo_hint", "undo", "recommended_action",
                    "requires_clarification", "can_select",
                )
            }
            return normalized

        return {
            "ok": True,
            "affected_paths": [],
            "warnings": [],
            "undo_hint": "",
            "recommended_action": None,
            "requires_clarification": False,
            "meta": {"tool": name, "result": result},
        }

    # catalog
    def catalog_status(self) -> Dict[str, Any]:
        return get_catalog_status()

    def catalog_refresh(self) -> Dict[str, Any]:
        clear_catalog_cache()
        st = refresh_catalog_state(emit_event=True)
        return {"status": st, "has_catalog": bool(ops_state.get_state().catalog)}

    def catalog_rebuild(self) -> Dict[str, Any]:
        rebuild_catalog_for_stage()
        st = refresh_catalog_state(emit_event=True)
        return {"status": st, "has_catalog": bool(ops_state.get_state().catalog)}

    # resolvers
    def resolve_design_id(self, design_id: str) -> Dict[str, Any]:
        return resolve_design_id(design_id)

    def resolve_instance_id(self, instance_id: str) -> Dict[str, Any]:
        return resolve_instance_id(instance_id)

    def resolve_occurrence_id(self, occurrence_id: str) -> Dict[str, Any]:
        return resolve_occurrence_id(occurrence_id)

    # scene
    def scene_select(self, prim_paths: List[str], replace: bool = True) -> Dict[str, Any]:
        return select_prim_paths(prim_paths, replace=replace)

    def scene_ghost_except(
        self,
        keep_paths: List[str],
        ghost_opacity: float = 0.08,
        root_path: str = "/Root/World",
        source_query: Optional[str] = None,
    ) -> Dict[str, Any]:
        return ghost_except(
            keep_paths=keep_paths,
            ghost_opacity=ghost_opacity,
            root_path=root_path,
            source_query=source_query,
        )

    def scene_hide_except(
        self,
        keep_paths: List[str],
        root_path: str = "/Root/World",
        source_query: Optional[str] = None,
    ) -> Dict[str, Any]:
        return hide_except(
            keep_paths=keep_paths,
            root_path=root_path,
            source_query=source_query,
        )

    def selection_get_current(self) -> Dict[str, Any]:
        prim_paths = get_current_selection_paths()
        return {
            "ok": True,
            "count": len(prim_paths),
            "prim_paths": prim_paths,
            "affected_paths": prim_paths,
            "selection_source": "viewport",
            "can_select": len(prim_paths) > 0,
            "recommended_action": "use_selected_paths" if prim_paths else "report_empty_selection",
            "warnings": [] if prim_paths else ["No objects are currently selected."],
            "undo_hint": "Selection lookup is non-destructive.",
        }

    def selection_get_parent_paths(self) -> Dict[str, Any]:
        parent_paths = get_current_selection_parent_paths()
        return {
            "ok": True,
            "count": len(parent_paths),
            "prim_paths": parent_paths,
            "affected_paths": parent_paths,
            "selection_source": "selection_parent_paths",
            "can_select": len(parent_paths) > 0,
            "recommended_action": "use_parent_paths" if parent_paths else "report_empty_selection",
            "warnings": [] if parent_paths else ["No parent assembly paths were found from the current selection."],
            "undo_hint": "Parent path lookup is non-destructive.",
        }

    def scene_ghost_except_selected(
        self,
        ghost_opacity: float = 0.08,
        root_path: str = "/Root/World",
        source_query: Optional[str] = None,
    ) -> Dict[str, Any]:
        prim_paths = get_current_selection_paths()
        if not prim_paths:
            return {
                "ok": False,
                "error": "No objects are currently selected.",
                "affected_paths": [],
                "warnings": ["No objects are currently selected."],
                "undo_hint": "No changes were applied.",
            }
        return ghost_except(
            keep_paths=prim_paths,
            ghost_opacity=ghost_opacity,
            root_path=root_path,
            source_query=source_query,
        )

    def scene_hide_except_selected(
        self,
        root_path: str = "/Root/World",
        source_query: Optional[str] = None,
    ) -> Dict[str, Any]:
        prim_paths = get_current_selection_paths()
        if not prim_paths:
            return {
                "ok": False,
                "error": "No objects are currently selected.",
                "affected_paths": [],
                "warnings": ["No objects are currently selected."],
                "undo_hint": "No changes were applied.",
            }
        return hide_except(
            keep_paths=prim_paths,
            root_path=root_path,
            source_query=source_query,
        )

    def scene_ghost_except_parent_of_selected(
        self,
        ghost_opacity: float = 0.08,
        root_path: str = "/Root/World",
        source_query: Optional[str] = None,
        prim_paths: Optional[List[str]] = None,
        **kwargs,
    ) -> Dict[str, Any]:
        parent_paths = get_current_selection_parent_paths()
        if not parent_paths:
            return {
                "ok": False,
                "error": "No parent assembly paths were found from the current selection.",
                "affected_paths": [],
                "warnings": ["No parent assembly paths were found from the current selection."],
                "undo_hint": "No changes were applied.",
            }
        return ghost_except(
            keep_paths=parent_paths,
            ghost_opacity=ghost_opacity,
            root_path=root_path,
            source_query=source_query,
        )


    def scene_hide_except_parent_of_selected(
        self,
        root_path: str = "/Root/World",
        source_query: Optional[str] = None,
        prim_paths: Optional[List[str]] = None,
        **kwargs,
    ) -> Dict[str, Any]:
        parent_paths = get_current_selection_parent_paths()
        if not parent_paths:
            return {
                "ok": False,
                "error": "No parent assembly paths were found from the current selection.",
                "affected_paths": [],
                "warnings": ["No parent assembly paths were found from the current selection."],
                "undo_hint": "No changes were applied.",
            }
        return hide_except(
            keep_paths=parent_paths,
            root_path=root_path,
            source_query=source_query,
        )

    def scene_focus_selected(self) -> Dict[str, Any]:
        prim_paths = get_current_selection_paths()
        if not prim_paths:
            return {
                "ok": False,
                "error": "No objects are currently selected.",
                "affected_paths": [],
                "warnings": ["No objects are currently selected."],
                "undo_hint": "No changes were applied.",
            }
        return focus_on(prim_paths)

    def scene_reset_view(self) -> Dict[str, Any]:
        return reset_view()

    def scene_undo(self) -> Dict[str, Any]:
        return scene_undo()

    def scene_redo(self) -> Dict[str, Any]:
        return scene_redo()

    def scene_focus_on(self, prim_paths: List[str]) -> Dict[str, Any]:
        return focus_on(prim_paths)

    def scene_search_text(self, query: str, max_results: int = 20) -> Dict[str, Any]:
        return search_text(query, max_results=max_results)

    # worksets
    def workset_save(self, name: str, description: str = "", source_query: Optional[str] = None) -> Dict[str, Any]:
        return save_workset(name=name, description=description, source_query=source_query)

    def workset_list(self) -> Dict[str, Any]:
        return list_worksets()

    def workset_load(self, workset_id: str) -> Dict[str, Any]:
        return load_workset(workset_id=workset_id)

    def workset_delete(self, workset_id: str) -> Dict[str, Any]:
        return delete_workset(workset_id=workset_id)
