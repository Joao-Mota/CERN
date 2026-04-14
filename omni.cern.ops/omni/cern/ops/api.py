from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from .scene.operations import (
    focus_on as _focus_on,
    get_camera_animation_enabled as _get_camera_animation_enabled,
    hide_except as _hide_except,
    reset_view as _reset_view,
    scene_redo as _scene_redo_op,
    scene_undo as _scene_undo_op,
    select_prim_paths as _select_prim_paths,
    set_camera_animation_enabled as _set_camera_animation_enabled,
)
from .worksets import delete_workset, list_worksets, load_workset, save_workset

from .catalog_service import (
    get_catalog_status as _get_catalog_status,
    load_catalog_for_stage as _load_catalog_for_stage,
    rebuild_catalog_for_stage as _rebuild_catalog_for_stage,
    refresh_catalog_state as _refresh_catalog_state,
    clear_catalog_cache as _clear_catalog_cache,
)
from .resolver import resolve_document_number, resolve_targets
from .search_service import search_text
from . import state as ops_state
from .spatial_service import (
    query_objects_in_box,
    query_objects_in_sphere,
    query_objects_near_prim,
    query_adjacent_objects,
    query_siblings,
)
from .selection_service import (
    get_current_selection_parent_paths,
    get_current_selection_paths,
)
from .task_data import (
    clear_task_csv_data,
    clear_task_data,
    get_task,
    get_task_csv_data_stats,
    get_task_data_stats,
    get_task_targets,
    get_tasks_for_element,
    get_tasks_for_layout_name,
    load_task_csv_data,
    load_task_data,
    rebuild_task_csv_matches_for_stage,
    rebuild_task_matches_for_stage,
    search_tasks,
    task_csv_data_ready,
    task_data_ready,
)

_TOOL_SPECS_PATH = Path(__file__).with_name("tool_specs.json")


def load_tool_specs() -> List[Dict[str, Any]]:
    with _TOOL_SPECS_PATH.open("r", encoding="utf-8") as f:
        data = json.load(f)

    if not isinstance(data, list):
        raise ValueError("tool_specs.json must contain a top-level list")

    return data


# -----------------------------------------------------------------------------
# Optional compatibility helpers
# -----------------------------------------------------------------------------

def get_stage():
    """
    If other modules still import get_stage() from api.py, keep it here.
    """
    import omni.usd

    ctx = omni.usd.get_context()
    return ctx.get_stage() if ctx else None


def scene_undo():
    return _scene_undo_op()


def scene_redo():
    return _scene_redo_op()


def scene_reset_view():
    return _reset_view()


def scene_focus_on(prim_paths):
    return _focus_on(prim_paths)


def scene_select(prim_paths, replace=True):
    return _select_prim_paths(prim_paths, replace=replace)


def scene_hide_except(keep_paths, root_path=None, source_query=None):
    return _hide_except(keep_paths=keep_paths, root_path=root_path, source_query=source_query)


def get_camera_animation_enabled():
    return _get_camera_animation_enabled()


def set_camera_animation_enabled(enabled: bool):
    return _set_camera_animation_enabled(enabled)


class CernOpsAPI:
    def __init__(self):
        self._tools = {
            # catalog
            "cern.catalog.status": self.catalog_status,
            "cern.catalog.refresh": self.catalog_refresh,
            "cern.catalog.rebuild": self.catalog_rebuild,

            # resolver
            "cern.resolve.document_number": self.resolve_document_number_tool,
            "cern.resolve.targets": self.resolve_targets_tool,

            # selection / scene
            "cern.scene.select": self.scene_select,
            "cern.scene.selection.current": self.selection_get_current,
            "cern.scene.selection.parents": self.selection_get_parent_paths,
            "cern.selection.get_current": self.selection_get_current,  # legacy alias
            "cern.selection.get_parent_paths": self.selection_get_parent_paths,  # legacy alias
            "cern.scene.hide_except": self.scene_hide_except,
            "cern.scene.hide_except_selected": self.scene_hide_except_selected,
            "cern.scene.hide_except_parent_of_selected": self.scene_hide_except_parent_of_selected,
            "cern.scene.focus_selected": self.scene_focus_selected,
            "cern.scene.focus_on": self.scene_focus_on,
            "cern.scene.reset_view": self.scene_reset_view,
            "cern.scene.undo": self.scene_undo,
            "cern.scene.redo": self.scene_redo,
            "cern.scene.search_text": self.scene_search_text,
            "cern.search.text": self.scene_search_text,

            # generic task data
            "cern.task.load": self.task_load,
            "cern.task.clear": self.task_clear,
            "cern.task.status": self.task_status,
            "cern.task.stats": self.task_stats,
            "cern.task.search": self.task_search,
            "cern.task.get": self.task_get,
            "cern.task.resolve_targets": self.task_resolve_targets,
            "cern.task.select": self.task_select,
            "cern.task.focus": self.task_focus,

            # legacy task CSV names
            "cern.task_csv.load": self.task_csv_load,
            "cern.task_csv.clear": self.task_csv_clear,
            "cern.task_csv.status": self.task_csv_status,
            "cern.task_csv.stats": self.task_csv_stats,
            "cern.task_csv.rebuild_matches": self.task_csv_rebuild_matches,
            "cern.task_csv.get_tasks_for_layout_name": self.task_csv_get_tasks_for_layout_name,

            # worksets
            "cern.workset.save": self.workset_save,
            "cern.workset.list": self.workset_list,
            "cern.workset.load": self.workset_load,
            "cern.workset.delete": self.workset_delete,

            # spatial queries
            "cern.spatial.objects_near": self.spatial_objects_near,
            "cern.spatial.adjacent": self.spatial_adjacent,
            "cern.spatial.objects_in_box": self.spatial_objects_in_box,
            "cern.spatial.siblings": self.spatial_siblings,
        }

        self._tool_specs = load_tool_specs()

    # Tool registry / dispatch

    def list_tools(self) -> List[str]:
        return sorted(self._tools.keys())

    def tool_specs(self) -> List[Dict[str, Any]]:
        return list(self._tool_specs)

    def can_handle(self, tool_name: str) -> bool:
        return tool_name in self._tools

    def dispatch(self, tool_name: str, args: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        fn = self._tools.get(tool_name)
        if fn is None:
            return {
                "ok": False,
                "error_code": "UNKNOWN_TOOL",
                "error": f"Unknown tool: {tool_name}",
                "user_message": f"I don't know how to run the tool '{tool_name}'.",
            }

        args = args or {}
        filtered_args = self._filter_supported_kwargs(fn, args)

        try:
            result = fn(**filtered_args)
            return self._normalize_tool_result(result)
        except Exception as e:
            import traceback
            print(f"[CernOpsAPI.dispatch] tool execution failed for {tool_name}: {e}")
            traceback.print_exc()
            return {
                "ok": False,
                "error_code": "TOOL_EXECUTION_ERROR",
                "error": str(e),
                "user_message": "I couldn't complete that action because of an internal tool error.",
            }

    def call(self, tool_name: str, **kwargs) -> Dict[str, Any]:
        return self.dispatch(tool_name, kwargs)

    def _normalize_tool_result(self, result: Any) -> Dict[str, Any]:
        if isinstance(result, dict):
            result.setdefault("ok", True)
            return result
        return {"ok": True, "result": result}

    def _filter_supported_kwargs(self, fn, kwargs: Dict[str, Any]) -> Dict[str, Any]:
        sig = inspect.signature(fn)
        allowed = set(sig.parameters.keys())
        return {k: v for k, v in kwargs.items() if k in allowed}

    def _dedupe_paths(self, paths: List[str]) -> List[str]:
        out: List[str] = []
        seen = set()
        for path in paths or []:
            if not isinstance(path, str):
                continue
            value = path.strip()
            if not value or value in seen:
                continue
            seen.add(value)
            out.append(value)
        return out

    def _resolve_task_reference(self, task_ref: str) -> tuple[Optional[str], Optional[Dict[str, Any]], List[Dict[str, Any]]]:
        ref = str(task_ref or "").strip()
        if not ref:
            return None, None, []

        task = get_task(ref)
        if task:
            return str(task.get("ID") or ref), task, [task]

        candidates = search_tasks(ref, limit=10)
        if not candidates:
            return None, None, []

        ref_norm = " ".join(ref.upper().split())
        exact_name_matches = [
            candidate for candidate in candidates
            if " ".join(str(candidate.get("NAME") or "").upper().split()) == ref_norm
        ]
        if len(exact_name_matches) == 1:
            task = exact_name_matches[0]
            return str(task.get("ID") or ""), task, candidates

        exact_id_matches = [
            candidate for candidate in candidates
            if " ".join(str(candidate.get("ID") or "").upper().split()) == ref_norm
        ]
        if len(exact_id_matches) == 1:
            task = exact_id_matches[0]
            return str(task.get("ID") or ""), task, candidates

        if len(candidates) == 1:
            task = candidates[0]
            return str(task.get("ID") or ""), task, candidates

        return None, None, candidates

    def _resolve_task_target_spec(self, target: Dict[str, Any]) -> Dict[str, Any]:
        stage = get_stage()

        prim_path = (target.get("prim_path") or "").strip()
        if prim_path:
            valid = False
            if stage is not None:
                try:
                    valid = stage.GetPrimAtPath(prim_path).IsValid()
                except Exception:
                    valid = False
            return {
                "target": dict(target),
                "resolution_mode": "prim_path",
                "affected_paths": [prim_path] if valid else [],
                "count": 1 if valid else 0,
                "warnings": [] if valid else [f"Prim path '{prim_path}' was not found in the current stage."],
            }

        document_number = (target.get("document_number") or "").strip()
        if document_number:
            result = resolve_document_number(document_number)
            return {
                "target": dict(target),
                "resolution_mode": "document_number",
                "affected_paths": result.get("affected_paths", []),
                "count": len(result.get("affected_paths", [])),
                "classification": result.get("classification"),
                "warnings": result.get("warnings", []),
            }

        query = (
            (target.get("query") or "").strip()
            or (target.get("element_layout_name") or "").strip()
            or (target.get("layout_name") or "").strip()
            or (target.get("prim_name") or "").strip()
            or (target.get("label") or "").strip()
        )
        if query:
            result = resolve_targets(query, action_intent="select")
            classification = result.get("classification")
            requires_clarification = bool(result.get("requires_clarification"))
            if classification in ("broad_confirm", "ambiguous", "weak_match") or requires_clarification:
                clarification = result.get("clarification_text") or f"Target '{query}' was not specific enough to resolve safely."
                affected_paths: List[str] = []
                warnings = [clarification]
            else:
                affected_paths = result.get("affected_paths", [])
                warnings = result.get("warnings", [])
            return {
                "target": dict(target),
                "resolution_mode": "semantic_search",
                "query": query,
                "classification": classification,
                "affected_paths": affected_paths,
                "count": len(affected_paths),
                "warnings": warnings,
            }

        return {
            "target": dict(target),
            "resolution_mode": "none",
            "affected_paths": [],
            "count": 0,
            "warnings": ["Task target did not contain any resolvable scene identifier."],
        }

    def _resolve_task_targets_internal(self, task_id: str) -> Dict[str, Any]:
        resolved_task_id, task, candidates = self._resolve_task_reference(task_id)
        if not task:
            return {
                "ok": False,
                "error": f"Task '{task_id}' was not found.",
                "task_id": task_id,
                "tasks": candidates,
                "targets": [],
                "target_results": [],
                "affected_paths": [],
                "count": 0,
            }

        targets = get_task_targets(resolved_task_id)
        if not targets:
            return {
                "ok": False,
                "error": f"Task '{resolved_task_id}' does not contain any scene target columns yet.",
                "task_id": resolved_task_id,
                "task_ref": task_id,
                "task": task,
                "targets": [],
                "target_results": [],
                "affected_paths": [],
                "count": 0,
                "warnings": [
                    "Add columns like TARGET_DOCUMENT_NUMBER, TARGET_ELEMENT_LAYOUT_NAME, TARGET_LAYOUT_NAME, TARGET_PRIM_PATH, or TARGET_QUERY to the CSV.",
                ],
            }

        target_results: List[Dict[str, Any]] = []
        all_paths: List[str] = []
        warnings: List[str] = []
        for target in targets:
            resolved = self._resolve_task_target_spec(target)
            target_results.append(resolved)
            all_paths.extend(resolved.get("affected_paths", []))
            warnings.extend(resolved.get("warnings", []))

        affected_paths = self._dedupe_paths(all_paths)
        ok = len(affected_paths) > 0
        return {
            "ok": ok,
            "task_id": resolved_task_id,
            "task_ref": task_id,
            "task": task,
            "tasks": [task],
            "targets": targets,
            "target_results": target_results,
            "affected_paths": affected_paths,
            "count": len(affected_paths),
            "warnings": warnings,
            "message": (
                f"Resolved {len(affected_paths)} scene object(s) for task '{resolved_task_id}'."
                if ok else
                f"I couldn't resolve any scene objects for task '{resolved_task_id}'."
            ),
        }

    # Catalog

    def catalog_status(self) -> Dict[str, Any]:
        return _get_catalog_status()

    def catalog_refresh(self) -> Dict[str, Any]:
        return _refresh_catalog_state()

    def catalog_rebuild(self, build_mode: Optional[str] = None) -> Dict[str, Any]:
        return _rebuild_catalog_for_stage(build_mode=build_mode)

    # Resolver

    def resolve_document_number_tool(self, document_number: str) -> Dict[str, Any]:
        return resolve_document_number(document_number)

    def resolve_targets_tool(
        self,
        query: str,
        max_results: int | None = None,
        action_intent: str | None = None,
    ) -> Dict[str, Any]:
        return resolve_targets(query, max_results=max_results, action_intent=action_intent)

    # Selection / scene

    def scene_select(self, prim_paths: List[str], replace: bool = True) -> Dict[str, Any]:
        return _select_prim_paths(prim_paths, replace=replace)

    def selection_get_current(self) -> Dict[str, Any]:
        paths = get_current_selection_paths()
        return {"ok": True, "affected_paths": paths, "count": len(paths)}

    def selection_get_parent_paths(self) -> Dict[str, Any]:
        paths = get_current_selection_parent_paths()
        return {"ok": True, "affected_paths": paths, "count": len(paths)}

    def scene_hide_except(
        self,
        keep_paths: List[str],
        root_path: str | None = None,
        source_query: Optional[str] = None,
    ) -> Dict[str, Any]:
        return _hide_except(keep_paths=keep_paths, root_path=root_path, source_query=source_query)

    def scene_hide_except_selected(
        self,
        root_path: str | None = None,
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
        return _hide_except(keep_paths=prim_paths, root_path=root_path, source_query=source_query)

    def scene_hide_except_parent_of_selected(
        self,
        root_path: str | None = None,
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
        return _hide_except(keep_paths=parent_paths, root_path=root_path, source_query=source_query)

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
        return _focus_on(prim_paths)

    def scene_focus_on(self, prim_paths: List[str]) -> Dict[str, Any]:
        return _focus_on(prim_paths)

    def scene_reset_view(self) -> Dict[str, Any]:
        return _reset_view()

    def scene_undo(self) -> Dict[str, Any]:
        return _scene_undo_op()

    def scene_redo(self) -> Dict[str, Any]:
        return _scene_redo_op()

    def scene_search_text(
        self,
        query: str,
        max_results: int | None = None,
        action_intent: str | None = None,
        emit_event: bool = True,
    ) -> Dict[str, Any]:
        result = search_text(query, max_results=max_results, action_intent=action_intent)

        if result.get("ok") and emit_event:
            ops_state.emit(
                ops_state.SEARCH_PERFORMED,
                {
                    "query": query,
                    "results": result.get("results", []),
                    "affected_paths": result.get("affected_paths", []),
                    "count": result.get("count", 0),
                    "classification": result.get("classification"),
                },
            )

        return result

    # Generic task API

    def task_load(self, task_source: str) -> Dict[str, Any]:
        load_task_data(task_source)
        return {"ok": True, "message": f"Loaded task data from {task_source}."}

    def task_clear(self) -> Dict[str, Any]:
        clear_task_data()
        return {"ok": True}

    def task_status(self) -> Dict[str, Any]:
        return {"ok": True, "ready": task_data_ready()}

    def task_stats(self) -> Dict[str, Any]:
        return {"ok": True, "stats": get_task_data_stats()}

    def task_search(self, query: str, limit: int = 10) -> Dict[str, Any]:
        tasks = search_tasks(query, limit=limit)
        return {
            "ok": True,
            "query": query,
            "tasks": tasks,
            "count": len(tasks),
        }

    def task_get(self, task_id: str) -> Dict[str, Any]:
        resolved_task_id, task, candidates = self._resolve_task_reference(task_id)
        if not task:
            return {
                "ok": False,
                "error": f"Task '{task_id}' was not found.",
                "task_id": task_id,
                "tasks": candidates,
                "count": 0,
            }
        return {
            "ok": True,
            "task_id": resolved_task_id,
            "task_ref": task_id,
            "task": task,
            "tasks": [task],
            "count": 1,
        }

    def task_resolve_targets(self, task_id: str) -> Dict[str, Any]:
        return self._resolve_task_targets_internal(task_id)

    def task_select(self, task_id: str, replace: bool = True) -> Dict[str, Any]:
        resolved = self._resolve_task_targets_internal(task_id)
        if not resolved.get("ok"):
            return resolved

        select_result = _select_prim_paths(resolved.get("affected_paths", []), replace=replace)
        select_result.update({
            "task_id": resolved.get("task_id", task_id),
            "task_ref": task_id,
            "task": resolved.get("task"),
            "targets": resolved.get("targets", []),
            "target_results": resolved.get("target_results", []),
        })
        return select_result

    def task_focus(self, task_id: str) -> Dict[str, Any]:
        resolved = self._resolve_task_targets_internal(task_id)
        if not resolved.get("ok"):
            return resolved

        focus_result = _focus_on(resolved.get("affected_paths", []))
        focus_result.update({
            "task_id": resolved.get("task_id", task_id),
            "task_ref": task_id,
            "task": resolved.get("task"),
            "targets": resolved.get("targets", []),
            "target_results": resolved.get("target_results", []),
        })
        return focus_result

    # Legacy task CSV API

    def task_csv_load(self, task_csv_path: str) -> Dict[str, Any]:
        load_task_csv_data(task_csv_path)
        return {"ok": True}

    def task_csv_clear(self) -> Dict[str, Any]:
        clear_task_csv_data()
        return {"ok": True}

    def task_csv_status(self) -> Dict[str, Any]:
        return {"ok": True, "ready": task_csv_data_ready()}

    def task_csv_stats(self) -> Dict[str, Any]:
        return {"ok": True, "stats": get_task_csv_data_stats()}

    def task_csv_rebuild_matches(self) -> Dict[str, Any]:
        rebuild_task_csv_matches_for_stage()
        return {"ok": True}

    def task_csv_get_tasks_for_layout_name(self, layout_name: str | None) -> Dict[str, Any]:
        return {"ok": True, "tasks": get_tasks_for_layout_name(layout_name)}

    # Worksets

    def workset_save(
        self,
        name: str,
        description: str = "",
        source_query: Optional[str] = None,
    ) -> Dict[str, Any]:
        return save_workset(name=name, description=description, source_query=source_query)

    def workset_list(self) -> Dict[str, Any]:
        return list_worksets()

    def workset_load(self, workset_id: str) -> Dict[str, Any]:
        return load_workset(workset_id=workset_id)

    def workset_delete(self, workset_id: str) -> Dict[str, Any]:
        return delete_workset(workset_id=workset_id)

    # -----------------------------------------------------------------
    # Spatial queries
    # -----------------------------------------------------------------

    def _extract_ref_path(self, prim_path=None, prim_paths=None) -> Optional[str]:
        """
        Extract a single prim path string from whatever the LLM sends.
        Handles: plain string, list of strings, nested resolver dict,
        or falls back to current selection.
        """
        ref = prim_path

        # If it's a dict (nested resolver result), extract paths from it
        if isinstance(ref, dict):
            ref = (ref.get("affected_paths") or ref.get("paths") or [None])[0]

        # If it's a list, take the first element
        if isinstance(ref, list):
            ref = ref[0] if ref else None

        # Try prim_paths if ref is still empty
        if not ref and prim_paths:
            if isinstance(prim_paths, dict):
                prim_paths = prim_paths.get("affected_paths") or prim_paths.get("paths") or []
            if isinstance(prim_paths, list) and prim_paths:
                ref = prim_paths[0]
                if isinstance(ref, dict):
                    ref = ref.get("prim_path") or ref.get("path")

        # Final fallback: current selection
        if not ref or not isinstance(ref, str):
            paths = get_current_selection_paths()
            ref = paths[0] if paths else None

        return ref if isinstance(ref, str) else None

    def spatial_objects_near(
        self,
        prim_path=None,
        prim_paths=None,
        expand_distance: float = 500.0,
        max_results: int = 50,
        **kwargs,
    ) -> Dict[str, Any]:
        """Find objects near a reference object."""
        ref = self._extract_ref_path(prim_path, prim_paths)
        if not ref:
            return {"ok": False, "error": "no_reference_prim", "results": [], "count": 0}

        try:
            dist = float(expand_distance) if not isinstance(expand_distance, dict) else 500.0
        except (TypeError, ValueError):
            dist = 500.0

        return query_objects_near_prim(
            reference_prim_path=ref,
            expand_distance=dist,
            max_results=int(max_results) if not isinstance(max_results, dict) else 50,
        )

    def spatial_adjacent(
        self,
        prim_path=None,
        prim_paths=None,
        tolerance: float = 10.0,
        max_results: int = 100,
        **kwargs,
    ) -> Dict[str, Any]:
        """Find objects adjacent to (touching) a reference object."""
        ref = self._extract_ref_path(prim_path, prim_paths)
        if not ref:
            return {"ok": False, "error": "no_reference_prim", "results": [], "count": 0}

        # Sanitize tolerance — LLM may pass a dict or string
        try:
            tol = float(tolerance) if not isinstance(tolerance, dict) else 10.0
        except (TypeError, ValueError):
            tol = 10.0

        return query_adjacent_objects(
            reference_prim_path=ref,
            tolerance=tol,
            max_results=int(max_results) if not isinstance(max_results, dict) else 50,
        )

    def spatial_objects_in_box(
        self,
        box_min: list = None,
        box_max: list = None,
        max_results: int = 100,
        **kwargs,
    ) -> Dict[str, Any]:
        """Find objects inside a bounding box region."""
        if not box_min or not box_max:
            return {"ok": False, "error": "box_min and box_max required", "results": [], "count": 0}
        from pxr import Gf
        mn = Gf.Vec3d(*[float(v) for v in box_min[:3]])
        mx = Gf.Vec3d(*[float(v) for v in box_max[:3]])
        return query_objects_in_box(box_min=mn, box_max=mx, max_results=int(max_results))

    def spatial_siblings(
        self,
        prim_path=None,
        prim_paths=None,
        max_results: int = 100,
        **kwargs,
    ) -> Dict[str, Any]:
        """Find sibling objects (same parent) of a reference object."""
        ref = self._extract_ref_path(prim_path, prim_paths)
        if not ref:
            return {"ok": False, "error": "no_reference_prim", "results": [], "count": 0}

        return query_siblings(reference_prim_path=ref, max_results=int(max_results))


_DEFAULT_API = CernOpsAPI()


def __getattr__(name: str):
    if hasattr(_DEFAULT_API, name):
        return getattr(_DEFAULT_API, name)
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")


def hide_except(
    keep_paths: List[str],
    root_path: str | None = None,
    source_query: Optional[str] = None,
) -> Dict[str, Any]:
    return _DEFAULT_API.scene_hide_except(
        keep_paths=keep_paths,
        root_path=root_path,
        source_query=source_query,
    )


def reset_view() -> Dict[str, Any]:
    return _DEFAULT_API.scene_reset_view()


def load_catalog_for_stage():
    return _load_catalog_for_stage()


def get_catalog_status():
    return _get_catalog_status()


def refresh_catalog_state(*args, **kwargs):
    return _refresh_catalog_state(*args, **kwargs)


def rebuild_catalog_for_stage(*args, **kwargs):
    return _rebuild_catalog_for_stage(*args, **kwargs)


def clear_catalog_cache():
    return _clear_catalog_cache()
