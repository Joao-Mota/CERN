from __future__ import annotations
from typing import Any, Dict, Optional, List, Tuple
import omni.usd
import carb.settings
import os
import re
import time
import difflib
import inspect
from .catalog.builder import build_catalog_from_stage
from .catalog.io import load_catalog_json, save_catalog_json
from .catalog.extract import tokenize
from . import state as ops_state
from .paths import current_catalog_path, snapshot_catalog_path
from .scene import (select_prim_paths,hide_except,reset_view,scene_undo as scene_undo_op,scene_redo as scene_redo_op,focus_on,set_camera_animation_enabled,get_camera_animation_enabled,)
from .worksets import (list_worksets,save_workset,load_workset,delete_workset,)

from .task_csv_service import (load_task_csv,rebuild_task_matches,clear_task_csv_index,is_task_csv_index_ready,get_tasks_for_layout_name,get_task_csv_stats,)

SEARCHABLE_TEXT_FIELDS = [
    "document_number",
    "definition",
    "cern_drawing_reference",
    "plm_id",
    "layout_name",
    "layout_doc_number",
    "layout_type_name",
    "layout_machine",
    "layout_description",
    "layout_detail_description",
    "element_description",
    "element_layout_name",
    "element_layout_type_name",
    "element_machine",
]

FIELD_WEIGHTS = {
    "document_number": 8.0,
    "plm_id": 8.0,
    "layout_doc_number": 7.0,
    "definition": 5.0,
    "layout_name": 4.5,
    "element_layout_name": 4.5,
    "cern_drawing_reference": 3.5,
    "layout_type_name": 2.5,
    "element_layout_type_name": 2.5,
    "layout_machine": 2.5,
    "element_machine": 2.5,
    "layout_description": 2.0,
    "layout_detail_description": 2.0,
    "element_description": 2.0,
}

SETTINGS_PREFIX = "/omni/cern/ops"
_CATALOG_CACHE: Dict[str, Any] = {"path": None, "data": None}
_SEARCH_INDEX_CACHE = {}
_SEARCH_RESULT_CACHE = {}

def get_stage():
    ctx = omni.usd.get_context()
    return ctx.get_stage() if ctx else None


class CernOpsAPI:
    """
    Deterministic operator façade exposed to the ChatUSD agent.
    """

    def __init__(self):
        self._tools = {
            "cern.resolve.targets": self.resolve_targets_tool,
            "cern.catalog.status": self.catalog_status,
            "cern.catalog.refresh": self.catalog_refresh,
            "cern.catalog.rebuild": self.catalog_rebuild,
            "cern.resolve.document_number": self.resolve_document_number,
            "cern.scene.select": self.scene_select,
            "cern.selection.get_current": self.selection_get_current,
            "cern.selection.get_parent_paths": self.selection_get_parent_paths,
            "cern.scene.hide_except": self.scene_hide_except,
            "cern.scene.hide_except_selected": self.scene_hide_except_selected,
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
                    "name": "cern.resolve.document_number",
                    "description": (
                        "Resolve an exact document_number into matching USD prim paths. "
                        "Use when the user provides a specific CERN document/item number and wants the matching objects."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {"document_number": {"type": "string"}},
                        "required": ["document_number"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "cern.resolve.targets",
                    "description": (
                        "Resolve a user-mentioned target expression into real USD prim paths. "
                        "If the query contains an ST/st identifier, treat it as a document number. "
                        "Otherwise perform semantic catalog/PLM search over names, descriptions, and tokens. "
                        "Use this before any scene operation when the user refers to objects by text."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {"type": "string"},
                            "max_results": {"type": "integer", "default": None},
                            "action_intent": {"type": "string", "description": "Optional intended action such as select, hide_except, ghost_except, or focus so broad-result handling can stay deterministic but intent-aware."},
                        },
                        "required": ["query"],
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
                            "max_results": {"type": "integer", "default": None},
                            "action_intent": {"type": "string", "description": "Optional intended action such as select, find, highlight, hide_except, ghost_except, or focus."},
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
                    "name": "cern.scene.hide_except",
                    "description": (
                        "Show only the target objects by hiding non-target sibling subtrees under the relevant root. "
                        "Use when the user explicitly wants isolation or stronger context removal, such as "
                        "'show only', 'isolate', 'hide everything else', 'only keep these visible', "
                        "or 'show just these'. "
                        "This is a stronger action than ghost_except. "
                        "REQUIRED: keep_paths must be resolved USD prim path strings like '/MyPrim'. "
                        "If you only have a document_number, call cern.resolve.document_number first to get prim paths, then pass those paths here. Never pass IDs or function descriptors."
                        "If the user mentions an identifier starting with ST or st, interpret it as a document number and resolve it first. Never pass raw ST identifiers directly as keep_paths."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "keep_paths": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "Resolved USD prim paths e.g. ['/Foo']. Not design IDs.",
                            },
                            "root_path": {"type": "string"},
                            "source_query": {"type": "string"},
                        },
                        "required": ["keep_paths"],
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
                            "root_path": {"type": "string"},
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
                            "root_path": {"type": "string"},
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
                        "Use when the user says 'zoom to', 'zoom into', 'focus on', 'look at', 'fly to', 'go to'"
                        "'center on', or 'show me' a specific element. "
                        "Call cern.resolve.targets first if you only have text or an identifier rather than real USD prim paths."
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
            return {
                "ok": False,
                "error_code": "UNKNOWN_TOOL",
                "error": f"Unknown tool '{tool_name}'",
                "user_message": "I couldn't complete that action because the requested tool does not exist.",
                "available": self.list_tools(),
            }

        filtered_kwargs, unexpected = self._filter_supported_kwargs(fn, kwargs)

        try:
            result = fn(**filtered_kwargs)

            response = {
                "ok": True,
                "result": result,
            }

            if unexpected:
                response["ignored_kwargs"] = unexpected

            return response

        except TypeError as e:
            return {
                "ok": False,
                "error_code": "TOOL_INVOCATION_ERROR",
                "error": str(e),
                "user_message": "I couldn't complete that action because the tool call was malformed.",
            }

        except Exception as e:
            return {
                "ok": False,
                "error_code": "TOOL_EXECUTION_ERROR",
                "error": str(e),
                "user_message": "I couldn't complete that action because of an internal tool error.",
            }

    def tool_specs(self) -> List[Dict[str, Any]]:
        return list(self._tool_specs)

    def can_handle(self, name: str) -> bool:
        return name in self._tools

    def dispatch(self, name: str, arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        t0 = time.perf_counter()
        print(f"[TIMING] CernOpsAPI.dispatch:start name={name} args={arguments}")

        raw = self.call(name, **(arguments or {}))
        print(f"[TIMING] CernOpsAPI.call took {time.perf_counter() - t0:.3f}s for {name}")

        t1 = time.perf_counter()
        normalized = self._normalize_tool_result(name, raw)
        print(f"[TIMING] normalize_tool_result took {time.perf_counter() - t1:.3f}s for {name}")
        print(f"[TIMING] CernOpsAPI.dispatch:TOTAL {time.perf_counter() - t0:.3f}s for {name}")

        return normalized

    _RESOLVER_TOOLS = frozenset({
        "cern.resolve.document_number",
        "cern.resolve.targets",
    })

    def _normalize_tool_result(self, name: str, raw: Dict[str, Any]) -> Dict[str, Any]:
        if not raw.get("ok", False):
            return {
                "ok": False,
                "affected_paths": [],
                "warnings": [],
                "undo_hint": "No changes were applied.",
                "recommended_action": None,
                "requires_clarification": False,
                "meta": {
                    "error": raw.get("error", "unknown_error"),
                    "error_code": raw.get("error_code"),
                    "user_message": raw.get("user_message"),
                },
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
                normalized["query"] = result.get("query")
                normalized["results"] = result.get("results", [])
                normalized["candidate_groups"] = result.get("candidate_groups", [])
                normalized["clarification_prompt"] = result.get("clarification_prompt")
                normalized["clarification_text"] = result.get("clarification_text")
                normalized["suggestion"] = result.get("suggestion")
                normalized["classification"] = result.get("classification")
                normalized["broad_query"] = bool(result.get("broad_query", False))
                normalized["narrowing_hints"] = result.get("narrowing_hints", [])
                normalized["resolution_mode"] = result.get("resolution_mode")
                normalized["match_count"] = result.get("match_count")
                normalized["broad_scope"] = result.get("broad_scope")
                normalized["safe_to_apply"] = bool(result.get("safe_to_apply", False))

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
    
    def _filter_supported_kwargs(self, fn, kwargs: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
        signature = inspect.signature(fn)
        parameters = signature.parameters

        if any(param.kind == inspect.Parameter.VAR_KEYWORD for param in parameters.values()):
            return dict(kwargs), []

        accepted = {
            name
            for name, param in parameters.items()
            if param.kind in (
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.KEYWORD_ONLY,
            )
        }

        filtered = {key: value for key, value in kwargs.items() if key in accepted}
        unexpected = [key for key in kwargs.keys() if key not in accepted]
        return filtered, unexpected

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
    def resolve_document_number(self, document_number: str) -> Dict[str, Any]:
        return resolve_document_number(document_number)
    
    def resolve_targets_tool(
        self,
        query: str,
        max_results: int | None = None,
        action_intent: str | None = None,
    ) -> Dict[str, Any]:
        return resolve_targets(query, max_results=max_results, action_intent=action_intent)

    # scene
    def scene_select(self, prim_paths: List[str], replace: bool = True) -> Dict[str, Any]:
        return select_prim_paths(prim_paths, replace=replace)

    def scene_hide_except(
        self,
        keep_paths,
        root_path: Optional[str] = None,
        source_query: Optional[str] = None,
    ) -> Dict[str, Any]:
        if isinstance(keep_paths, str):
            keep_paths = [keep_paths]
        elif keep_paths is None:
            keep_paths = []

        keep_paths = _coerce_keep_paths_to_real_prim_paths(keep_paths)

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

    def scene_hide_except_selected(
        self,
        root_path: str = None,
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


    def scene_hide_except_parent_of_selected(
        self,
        root_path: str = None,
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
        return scene_undo_op()

    def scene_redo(self) -> Dict[str, Any]:
        return scene_redo_op()

    def scene_focus_on(self, prim_paths: List[str]) -> Dict[str, Any]:
        return focus_on(prim_paths)

    def scene_search_text(
        self,
        query: str,
        max_results: int | None = None,
        action_intent: str | None = None,
    ) -> Dict[str, Any]:
        return search_text(query, max_results=max_results, action_intent=action_intent)

    # worksets
    def workset_save(self, name: str, description: str = "", source_query: Optional[str] = None) -> Dict[str, Any]:
        return save_workset(name=name, description=description, source_query=source_query)

    def workset_list(self) -> Dict[str, Any]:
        return list_worksets()

    def workset_load(self, workset_id: str) -> Dict[str, Any]:
        return load_workset(workset_id=workset_id)

    def workset_delete(self, workset_id: str) -> Dict[str, Any]:
        return delete_workset(workset_id=workset_id)
    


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

# task CSV data

def load_task_csv_data(task_csv_path: str) -> None:
    load_task_csv(task_csv_path)


def rebuild_task_csv_matches_for_stage() -> None:
    catalog = load_catalog_for_stage()
    if not catalog:
        rebuild_task_matches([])
        return

    names = []
    seen = set()

    for item in catalog.get("items", []):
        name = item.get("element_layout_name")
        if name and name not in seen:
            names.append(name)
            seen.add(name)

    rebuild_task_matches(names)


def clear_task_csv_data() -> None:
    clear_task_csv_index()


def task_csv_data_ready() -> bool:
    return is_task_csv_index_ready()


def get_tasks_for_layout_name_api(layout_name: str | None):
    return get_tasks_for_layout_name(layout_name)


def get_tasks_for_layout_name(layout_name: str | None):
    from .task_csv_service import get_tasks_for_layout_name as _get
    return _get(layout_name)


def get_task_csv_data_stats():
    return get_task_csv_stats()

# Catalog API

def clear_catalog_cache() -> None:
    _CATALOG_CACHE.update({"path": None, "data": None})


def get_catalog_status() -> Dict[str, Any]:
    stage = get_stage()
    if stage is None:
        return {"loaded": False, "reason": "no_stage"}

    path = current_catalog_path(stage)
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

    index_xforms_only = bool(s.get(f"{SETTINGS_PREFIX}/catalog/index_xforms_only"))

    catalog = build_catalog_from_stage(
        stage=stage,
        index_xforms_only=index_xforms_only,
    )

    current_path = current_catalog_path(stage)
    save_catalog_json(f"{current_path}.tmp", catalog)
    os.replace(f"{current_path}.tmp", current_path)

    snap_path = snapshot_catalog_path(stage)
    try:
        save_catalog_json(snap_path, catalog)
    except Exception as e:
        print(f"[omni.cern.ops] Warning: failed to save snapshot catalog: {e}")

    _CATALOG_CACHE.update({"path": current_path, "data": catalog})
    _SEARCH_INDEX_CACHE.clear()
    _SEARCH_RESULT_CACHE.clear()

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



# Resolver helpers

def resolve_document_number(document_number: str) -> Dict[str, Any]:
    cat = load_catalog_for_stage()
    if not cat:
        return {
            "ok": False,
            "error": "no_catalog",
            "document_number": document_number,
            "count": 0,
            "prim_paths": [],
        }

    idxs = cat.get("index", {}).get("by_document_number", {}).get(document_number, [])
    prim_paths = [cat["items"][i]["prim_path"] for i in idxs]

    print("[resolve_document_number] input:", document_number)
    print("[resolve_document_number] by_document_number keys sample:", list(cat.get("index", {}).get("by_document_number", {}).keys())[:10])
    print("[resolve_document_number] matched idxs:", idxs)

    return {
        "ok": True,
        "resolver": "document_number",
        "query_value": document_number,
        "count": len(prim_paths),
        "prim_paths": prim_paths,
        "requires_clarification": False,
        "can_select": len(prim_paths) > 0,
        "recommended_action": "select_resolved_paths" if prim_paths else "report_not_found",
        "undo_hint": "Selection is non-destructive." if prim_paths else "",
    }

_ST_DOCUMENT_RE = re.compile(r"\bST\d[\w\-]*\b", re.IGNORECASE)

def _coerce_keep_paths_to_real_prim_paths(keep_paths) -> List[str]:
    if isinstance(keep_paths, str):
        keep_paths = [keep_paths]
    elif keep_paths is None:
        keep_paths = []

    resolved: List[str] = []

    for value in keep_paths:
        if not isinstance(value, str):
            continue

        candidate = value.strip().strip('"').strip("'")
        if not candidate:
            continue

        if candidate.startswith("/"):
            resolved.append(candidate)
            continue

        r = resolve_targets(candidate, max_results=None)
        resolved.extend(r.get("affected_paths", []))

    out = []
    seen = set()
    for p in resolved:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out

def resolve_targets(query: str, max_results: int | None = None, action_intent: str | None = None) -> Dict[str, Any]:
    t0 = time.perf_counter()
    print(f"[TIMING] resolve_targets:start query={query!r} action_intent={action_intent!r}")

    query = (query or "").strip()
    if not query:
        return {
            "ok": False,
            "error": "empty_query",
            "affected_paths": [],
            "results": [],
            "candidate_groups": [],
            "requires_clarification": False,
            "recommended_action": "none",
        }

    m = _ST_DOCUMENT_RE.search(query)
    if m:
        document_number = m.group(0)
        r = resolve_document_number(document_number)
        print(f"[TIMING] resolve_targets:document_number branch took {time.perf_counter() - t0:.3f}s")
        return {
            "ok": r.get("ok", False),
            "query": query,
            "resolution_mode": "document_number",
            "affected_paths": r.get("prim_paths", []),
            "results": [],
            "candidate_groups": [],
            "requires_clarification": False,
            "recommended_action": "select_or_apply" if r.get("prim_paths") else "none",
            "warnings": [] if r.get("prim_paths") else [f"No matches found for document number {document_number}."],
        }

    t_search = time.perf_counter()
    r = search_text(query, max_results=max_results, action_intent=action_intent)
    print(f"[TIMING] resolve_targets:search_text took {time.perf_counter() - t_search:.3f}s")

    print("[resolve_targets]", {
        "query": query,
        "classification": r.get("classification"),
        "requires_clarification": r.get("requires_clarification"),
        "clarification_text": r.get("clarification_text"),
        "recommended_action": r.get("recommended_action"),
        "count": len(r.get("affected_paths", [])),
    })

    return {
        "ok": r.get("ok", False),
        "query": query,
        "resolution_mode": "semantic_search",
        "affected_paths": r.get("affected_paths", []),
        "results": r.get("results", []),
        "candidate_groups": r.get("candidate_groups", []),
        "requires_clarification": r.get("requires_clarification", False),
        "clarification_prompt": r.get("clarification_prompt"),
        "clarification_text": r.get("clarification_text"),
        "suggestion": r.get("suggestion"),
        "classification": r.get("classification"),
        "broad_query": r.get("broad_query", False),
        "narrowing_hints": r.get("narrowing_hints", []),
        "recommended_action": r.get("recommended_action", "none"),
        "match_count": r.get("match_count", len(r.get("affected_paths", []))),
        "broad_scope": r.get("broad_scope"),
        "safe_to_apply": bool(r.get("safe_to_apply", False)),
        "warnings": [] if r.get("affected_paths") else [f"No matches found for '{query}'."],
    }



# Search

def _catalog_cache_key(cat: Dict[str, Any]) -> str:
    meta = cat.get("meta", {})
    return "|".join([
        str(meta.get("usd_root_identifier", "")),
        str(meta.get("built_at", "")),
        str(meta.get("catalog_version", "")),
        str(len(cat.get("items", []))),
    ])


def _build_search_index(cat: Dict[str, Any]) -> Dict[str, Any]:
    if cat.get("search_index"):
        return _hydrate_search_index(cat)
    return _build_legacy_search_index(cat)


def _hydrate_search_index(cat: Dict[str, Any]) -> Dict[str, Any]:
    items = cat.get("items", [])
    search = cat.get("search_index", {})
    exact_indexes = cat.get("index", {})

    item_search_texts: List[Dict[str, str]] = []
    for item in items:
        item_search_texts.append({
            field: _norm_text(str(item.get(field) or ""))
            for field in SEARCHABLE_TEXT_FIELDS
        })

    token_to_id = {
        str(tok): int(tok_id)
        for tok, tok_id in (search.get("token_to_id") or {}).items()
    }
    id_to_token = {tok_id: tok for tok, tok_id in token_to_id.items()}

    postings = {
        int(tok_id): set(item_ids)
        for tok_id, item_ids in (search.get("postings") or {}).items()
    }

    df = {
        int(tok_id): int(freq)
        for tok_id, freq in (search.get("df") or {}).items()
    }

    item_token_ids = [
        [int(tok_id) for tok_id in token_ids]
        for token_ids in (search.get("item_token_ids") or [])
    ]
    item_group_labels = list(search.get("item_group_labels") or [])
    item_depths = list(search.get("item_depths") or [])

    return {
        "raw_items": items,
        "token_to_id": token_to_id,
        "id_to_token": id_to_token,
        "postings": postings,
        "df": df,
        "item_token_ids": item_token_ids,
        "item_group_labels": item_group_labels,
        "item_depths": item_depths,
        "exact_indexes": exact_indexes,
        "item_search_texts": item_search_texts,
    }


def _build_legacy_search_index(cat: Dict[str, Any]) -> Dict[str, Any]:
    items = cat.get("items", [])
    token_to_id: Dict[str, int] = {}
    postings: Dict[int, set[int]] = {}
    item_token_ids: List[List[int]] = []
    item_group_labels: List[str] = []
    item_depths: List[int] = []
    item_search_texts: List[Dict[str, str]] = []

    for idx, item in enumerate(items):
        fields = [str(item.get(f) or "") for f in SEARCHABLE_TEXT_FIELDS]
        searchable_text = _norm_text(" ".join(fields))

        item_search_texts.append({
            field: _norm_text(str(item.get(field) or ""))
            for field in SEARCHABLE_TEXT_FIELDS
        })

        item_tokens = set(tokenize(searchable_text))
        item_tokens = {_norm_text(t) for t in item_tokens if _norm_text(t)}

        token_ids: List[int] = []
        for tok in sorted(item_tokens):
            tok_id = token_to_id.setdefault(tok, len(token_to_id))
            token_ids.append(tok_id)
            postings.setdefault(tok_id, set()).add(idx)

        item_token_ids.append(token_ids)
        item_group_labels.append(
            str(
                item.get("definition")
                or item.get("layout_name")
                or item.get("element_layout_name")
                or item.get("document_number")
                or item.get("layout_doc_number")
                or item.get("plm_id")
                or "Unnamed"
            )
        )
        item_depths.append(str(item.get("prim_path") or "").count("/"))

    df = {tok_id: len(item_ids) for tok_id, item_ids in postings.items()}

    return {
        "raw_items": items,
        "token_to_id": token_to_id,
        "id_to_token": {v: k for k, v in token_to_id.items()},
        "postings": postings,
        "df": df,
        "item_token_ids": item_token_ids,
        "item_group_labels": item_group_labels,
        "item_depths": item_depths,
        "exact_indexes": cat.get("index", {}),
        "item_search_texts": item_search_texts,
    }


def _get_search_index(cat: Dict[str, Any]) -> Dict[str, Any]:
    key = _catalog_cache_key(cat)
    cached = _SEARCH_INDEX_CACHE.get(key)
    if cached is not None:
        return cached

    idx = _build_search_index(cat)
    _SEARCH_INDEX_CACHE.clear()
    _SEARCH_INDEX_CACHE[key] = idx
    return idx


def _prune_descendant_results(results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    ordered = sorted(
        (r for r in results if r.get("prim_path")),
        key=lambda r: (r["prim_path"].count("/"), r["prim_path"])
    )

    kept: List[Dict[str, Any]] = []
    kept_paths: List[str] = []

    for r in ordered:
        p = r["prim_path"]
        if any(p.startswith(parent + "/") for parent in kept_paths):
            continue
        kept.append(r)
        kept_paths.append(p)

    return kept


def _norm_text(s: str) -> str:
    return " ".join((s or "").lower().replace("-", " ").replace("_", " ").split())

def _expand_query_tokens(q_tokens: List[str]) -> List[str]:
    out: List[str] = []
    seen = set()

    def add(tok: str):
        tok = _norm_text(tok)
        if tok and tok not in seen:
            seen.add(tok)
            out.append(tok)

    for tok in q_tokens:
        add(tok)

        # simple plural/singular normalization
        if tok.endswith("ies") and len(tok) > 4:
            add(tok[:-3] + "y")
        elif tok.endswith("es") and len(tok) > 4:
            add(tok[:-2])
        elif tok.endswith("s") and len(tok) > 3:
            add(tok[:-1])

    return out


def _fuzzy_ratio(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, _norm_text(a), _norm_text(b)).ratio()


def _correct_query_tokens(q_tokens: List[str], token_to_id: Dict[str, int]) -> List[str]:
    vocab = list(token_to_id.keys())
    out: List[str] = []
    seen = set()

    for qt in q_tokens:
        if qt in token_to_id:
            if qt not in seen:
                out.append(qt)
                seen.add(qt)
            continue

        for cand in difflib.get_close_matches(qt, vocab, n=2, cutoff=0.88):
            if cand not in seen:
                out.append(cand)
                seen.add(cand)

    return out


def _reduce_candidates(
    candidate_ids: set[int],
    matched_token_ids: List[int],
    postings: Dict[int, set[int]],
) -> set[int]:
    if not matched_token_ids:
        return candidate_ids

    rare_first = sorted(matched_token_ids, key=lambda tid: len(postings.get(tid, ())))
    reduced = set(candidate_ids)

    for tid in rare_first[:2]:
        reduced &= postings.get(tid, set())

    if reduced:
        return reduced

    reduced = set()
    for tid in rare_first[:2]:
        reduced |= (postings.get(tid, set()) & candidate_ids)

    return reduced or candidate_ids


def _score_candidate(
    item: Dict[str, Any],
    item_search_text: Dict[str, str],
    q_tokens: List[str],
    token_to_id: Dict[str, int],
    df: Dict[int, int],
) -> float:
    score = 0.0

    for field, weight in FIELD_WEIGHTS.items():
        if not isinstance(weight, (int, float)):
            continue

        text = item_search_text.get(field, "")
        if not text:
            continue

        for qt in q_tokens:
            if not qt:
                continue
            if qt in text:
                tok_id = token_to_id.get(qt)
                df_val = 1
                if tok_id is not None:
                    try:
                        df_val = int(df.get(tok_id, 1))
                    except Exception:
                        df_val = 1
                if df_val <= 0:
                    df_val = 1

                rarity_bonus = 1.0 / df_val
                score += float(weight) * (1.0 + 5.0 * rarity_bonus)

    qnorm = _norm_text(" ".join(q_tokens))
    if qnorm:
        if qnorm == _norm_text(str(item.get("document_number") or "")):
            score += 50.0
        if qnorm == _norm_text(str(item.get("plm_id") or "")):
            score += 50.0
        if qnorm == _norm_text(str(item.get("layout_doc_number") or "")):
            score += 40.0
        if qnorm == _norm_text(str(item.get("layout_name") or "")):
            score += 35.0
        if qnorm == _norm_text(str(item.get("element_layout_name") or "")):
            score += 35.0

    return float(score)

def _try_exact_identifier_match(cat: Dict[str, Any], query: str) -> Optional[Dict[str, Any]]:
    items = cat.get("items", [])
    idx = cat.get("index", {})

    exact_maps = [
        idx.get("by_document_number", {}),
        idx.get("by_plm_id", {}),
        idx.get("by_layout_doc_number", {}),
        idx.get("by_layout_name_exact", {}),
        idx.get("by_element_layout_name_exact", {}),
    ]

    raw_query = (query or "").strip()
    normalized_query = _norm_text(raw_query)

    probe_values = [
        raw_query,
        normalized_query,
        raw_query.upper(),
        raw_query.lower(),
        normalized_query.upper(),
        normalized_query.lower(),
    ]

    for mp in exact_maps:
        for probe in probe_values:
            item_ids = mp.get(probe)
            if not item_ids:
                continue

            results = []
            for i in item_ids:
                item = items[i]
                results.append({
                    "prim_path": item["prim_path"],
                    "score": 100.0,
                    **{f: item.get(f) for f in SEARCHABLE_TEXT_FIELDS},
                    "parent_path": item.get("parent_path"),
                })

            results = _prune_descendant_results(results)
            affected_paths = [r["prim_path"] for r in results]

            return {
                "ok": True,
                "query": raw_query,
                "count": len(results),
                "results": results,
                "affected_paths": affected_paths,
                "requires_clarification": False,
                "clarification_prompt": None,
                "clarification_text": None,
                "candidate_groups": [],
                "recommended_action": "select_or_apply" if affected_paths else "none",
                "suggestion": None,
                "classification": "clear" if affected_paths else "none",
                "broad_query": False,
                "narrowing_hints": [],
                "match_count": len(affected_paths),
                "broad_scope": "clear" if affected_paths else "none",
                "safe_to_apply": bool(affected_paths),
            }

    return None

def _make_narrowing_hints(query: str, candidate_groups: list[dict]) -> list[str]:
    q = (query or "").strip()
    hints = [
        f'Specify a type for "{q}"',
        f'Specify a sector or area for "{q}"',
        f'Specify a parent assembly for "{q}"',
    ]

    labels = [g.get("label") for g in candidate_groups[:3] if g.get("label")]
    for label in labels:
        hints.append(f'Use a more specific name like "{label}"')

    # remove duplicates while preserving order
    out = []
    seen = set()
    for h in hints:
        if h not in seen:
            seen.add(h)
            out.append(h)
    return out[:5]


def _classify_search_result(
    query: str,
    candidate_groups: list[dict],
    results: list[dict],
    action_intent: str | None = None,
) -> dict:
    if not results:
        return {
            "classification": "none",
            "requires_clarification": False,
            "recommended_action": "none",
            "clarification_text": None,
            "suggestion": None,
            "broad_query": False,
            "narrowing_hints": [],
            "match_count": 0,
            "broad_scope": "none",
            "safe_to_apply": False,
        }

    top_score = candidate_groups[0]["top_score"] if candidate_groups else 0.0
    second_score = candidate_groups[1]["top_score"] if len(candidate_groups) > 1 else 0.0
    score_gap = top_score - second_score
    top_label = candidate_groups[0]["label"] if candidate_groups else None

    total_results = len(results)
    total_groups = len(candidate_groups)
    top_group_count = candidate_groups[0]["count"] if candidate_groups else 0
    intent = (action_intent or "").strip().lower()
    low_risk_intents = {"select", "highlight", "find", "search"}
    scene_apply_intents = {"hide_except", "ghost_except", "focus"}
    broad_count = total_results > 25 or top_group_count > 10 or total_groups > 6

    dominant_group = (
        total_groups == 1
        or (
            candidate_groups
            and top_group_count >= max(10, int(0.75 * total_results))
            and total_groups <= 3
        )
    )

    if broad_count:
        hints = _make_narrowing_hints(query, candidate_groups)

        if dominant_group and total_results <= 300 and intent in (low_risk_intents | scene_apply_intents):
            return {
                "classification": "broad_actionable",
                "requires_clarification": False,
                "recommended_action": "select_or_apply",
                "clarification_text": (
                    f"I found {total_results} matches for '{query}' and they form one coherent set."
                ),
                "suggestion": top_label,
                "broad_query": True,
                "narrowing_hints": hints,
                "match_count": total_results,
                "broad_scope": "coherent_many",
                "safe_to_apply": True,
            }

        return {
            "classification": "broad_confirm",
            "requires_clarification": True,
            "recommended_action": "narrow_or_confirm",
            "clarification_text": (
                f"I found {total_results} matches for '{query}'. "
                f"Do you want me to apply this to all of them, or narrow by type, sector, or parent assembly?"
            ),
            "suggestion": top_label,
            "broad_query": True,
            "narrowing_hints": hints,
            "match_count": total_results,
            "broad_scope": "coherent_many" if dominant_group else "mixed_many",
            "safe_to_apply": False,
        }

    # 2) ambiguous
    if len(candidate_groups) > 1 and score_gap <= 1.2:
        group_names = [g["label"] for g in candidate_groups[:5]]
        return {
            "classification": "ambiguous",
            "requires_clarification": True,
            "recommended_action": "ask_clarification",
            "clarification_text": f"I found several plausible matches for '{query}': {', '.join(group_names)}. Which one did you mean?",
            "suggestion": top_label,
            "broad_query": False,
            "narrowing_hints": [],
            "match_count": total_results,
            "broad_scope": "multiple_groups",
            "safe_to_apply": False,
        }

    # 3) weak match
    if top_score < 4.5 and top_label:
        return {
            "classification": "weak_match",
            "requires_clarification": True,
            "recommended_action": "ask_clarification",
            "clarification_text": f'Did you mean "{top_label}"?',
            "suggestion": top_label,
            "broad_query": False,
            "narrowing_hints": [],
            "match_count": total_results,
            "broad_scope": "weak",
            "safe_to_apply": False,
        }

    # 4) clear
    return {
        "classification": "clear",
        "requires_clarification": False,
        "recommended_action": "select_or_apply",
        "clarification_text": None,
        "suggestion": top_label,
        "broad_query": False,
        "narrowing_hints": [],
        "match_count": total_results,
        "broad_scope": "clear",
        "safe_to_apply": True,
    }

def search_text(
    query: str,
    max_results: int | None = None,
    action_intent: str | None = None,
) -> Dict[str, Any]:
    
    t0 = time.perf_counter()
    print(f"[TIMING] search_text:start query={query!r} action_intent={action_intent!r} max_results={max_results}")
    
    query = (query or "").strip()

    if max_results is not None:
        try:
            max_results = int(max_results)
        except Exception:
            max_results = None

        if max_results <= 0:
            max_results = None

    if not query:
        return {
            "ok": False,
            "query": query,
            "count": 0,
            "results": [],
            "affected_paths": [],
            "requires_clarification": False,
            "clarification_prompt": None,
            "clarification_text": None,
            "candidate_groups": [],
            "recommended_action": "none",
            "suggestion": None,
            "classification": "none",
            "broad_query": False,
            "narrowing_hints": [],
            "match_count": 0,
            "broad_scope": "none",
            "safe_to_apply": False,
        }

    cat = load_catalog_for_stage()
    if not cat:
        return {
            "ok": False,
            "query": query,
            "error": "no_catalog",
            "count": 0,
            "results": [],
            "affected_paths": [],
            "requires_clarification": False,
            "clarification_prompt": None,
            "clarification_text": None,
            "candidate_groups": [],
            "recommended_action": "none",
            "suggestion": None,
            "classification": "none",
            "broad_query": False,
            "narrowing_hints": [],
            "match_count": 0,
            "broad_scope": "none",
            "safe_to_apply": False,
        }
    
    t_index = time.perf_counter()
    print(f"[TIMING] search_text:index ready in {t_index - t0:.3f}s")

    normalized_query = _norm_text(query)

    exact = _try_exact_identifier_match(cat, normalized_query)
    if exact is not None:
        return exact

    index = _get_search_index(cat)
    items = index["raw_items"]
    token_to_id = index["token_to_id"]
    postings = index["postings"]
    df = index["df"]

    q_tokens = list(dict.fromkeys(tokenize(normalized_query)))
    q_tokens = [_norm_text(t) for t in q_tokens if _norm_text(t)]
    q_tokens = _expand_query_tokens(q_tokens)

    t_tokens = time.perf_counter()
    print(f"[TIMING] search_text:tokenization took {t_tokens - t_index:.3f}s q_tokens={q_tokens}")

    matched_token_ids: List[int] = []
    candidate_ids: set[int] = set()

    for qt in q_tokens:
        tok_id = token_to_id.get(qt)
        if tok_id is not None:
            matched_token_ids.append(tok_id)
            candidate_ids |= postings.get(tok_id, set())

    corrected_tokens: List[str] = []
    if not candidate_ids and q_tokens:
        if len(q_tokens) <= 2 and len(token_to_id) <= 20000:    
            corrected_tokens = _correct_query_tokens(q_tokens, token_to_id)
            for qt in corrected_tokens:
                tok_id = token_to_id.get(qt)
                if tok_id is not None:
                    matched_token_ids.append(tok_id)
                    candidate_ids |= postings.get(tok_id, set())

    if not candidate_ids:
        return {
            "ok": True,
            "query": query,
            "count": 0,
            "results": [],
            "affected_paths": [],
            "requires_clarification": False,
            "clarification_prompt": None,
            "clarification_text": None,
            "candidate_groups": [],
            "recommended_action": "none",
            "suggestion": f"No strong matches found for '{query}'." if query else None,
            "classification": "none",
            "broad_query": False,
            "narrowing_hints": [],
            "match_count": 0,
            "broad_scope": "none",
            "safe_to_apply": False,
        }

    if len(candidate_ids) > 200:
        candidate_ids = _reduce_candidates(candidate_ids, matched_token_ids, postings)

    t_candidates = time.perf_counter()
    print(f"[TIMING] search_text:candidate collection took {t_candidates - t_tokens:.3f}s candidates={len(candidate_ids)}")
    carb.log_warn(f"[search] query={query!r} q_tokens={q_tokens} candidates={len(candidate_ids)}")

    scoring_tokens = q_tokens if q_tokens else corrected_tokens
    item_search_texts = index["item_search_texts"]

    scored: List[tuple[float, int, Dict[str, Any]]] = []
    for item_idx in candidate_ids:
        item = items[item_idx]
        score = _score_candidate(
            item=item,
            item_search_text=item_search_texts[item_idx],
            q_tokens=scoring_tokens,
            token_to_id=token_to_id,
            df=df,
        )

        if score <= 0.0:
            continue

        scored.append((score, item_idx, item))

    scored.sort(key=lambda x: (-x[0], index["item_depths"][x[1]], x[2].get("prim_path", "")))

    t_score = time.perf_counter()
    print(f"[TIMING] search_text:scoring took {t_score - t_candidates:.3f}s scored={len(scored)}")
    raw_results: List[Dict[str, Any]] = []

    candidate_cap = None if max_results is None else max_results * 3
    selected_scored = scored if candidate_cap is None else scored[:candidate_cap]

    for score, item_idx, item in selected_scored:
        raw_results.append({
            "prim_path": item["prim_path"],
            "score": round(score, 6),
            **{f: item.get(f) for f in SEARCHABLE_TEXT_FIELDS},
            "parent_path": item.get("parent_path"),
            "_item_idx": item_idx,
        })

    raw_results = _prune_descendant_results(raw_results)
    if max_results is not None:
        raw_results = raw_results[:max_results]

    candidate_groups_map: Dict[str, Dict[str, Any]] = {}

    for result in raw_results:
        item_idx = result["_item_idx"]
        item = items[item_idx]

        if item_idx < len(index["item_group_labels"]):
            label = index["item_group_labels"][item_idx]
        else:
            label = (
                item.get("definition")
                or item.get("layout_name")
                or item.get("element_layout_name")
                or item.get("document_number")
                or item.get("layout_doc_number")
                or item.get("plm_id")
                or "Unnamed"
            )

        score_value = result.get("score")
        if not isinstance(score_value, (int, float)):
            score_value = 0.0

        group = candidate_groups_map.setdefault(label, {
            "label": str(label),
            "count": 0,
            "paths": [],
            "top_score": float(score_value),
        })

        group["count"] += 1
        group["paths"].append(result["prim_path"])
        if score_value > group["top_score"]:
            group["top_score"] = float(score_value)

    candidate_groups = sorted(
        candidate_groups_map.values(),
        key=lambda g: (-g["top_score"], -g["count"], g["label"])
    )

    t_group = time.perf_counter()
    print(f"[TIMING] search_text:group/classify took {t_group - t_score:.3f}s")
    print(f"[TIMING] search_text:TOTAL {t_group - t0:.3f}s")

    for r in raw_results:
        r.pop("_item_idx", None)

    classification_info = _classify_search_result(
        query=query,
        candidate_groups=candidate_groups,
        results=raw_results,
        action_intent=action_intent,
    )

    affected_paths = [r["prim_path"] for r in raw_results]

    return {
        "ok": True,
        "query": query,
        "count": len(raw_results),
        "results": raw_results,
        "affected_paths": affected_paths,
        "candidate_groups": candidate_groups[:10],
        **classification_info,
    }
