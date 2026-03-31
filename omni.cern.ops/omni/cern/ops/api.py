from __future__ import annotations
from typing import Any, Dict, Optional, List, Tuple
import omni.usd
import carb.settings
import os
import re
import difflib
import inspect
from .catalog.builder import build_catalog_from_stage
from .catalog.io import load_catalog_json, save_catalog_json
from .catalog.extract import tokenize
from . import state as ops_state
from .paths import current_catalog_path, snapshot_catalog_path
from .scene import (
    select_prim_paths,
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

from .task_csv_service import (
    load_task_csv,
    rebuild_task_matches,
    clear_task_csv_index,
    is_task_csv_index_ready,
    get_tasks_for_layout_name,
    get_task_csv_stats,
)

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
    "layout_machine",
    "element_layout_name",
]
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
                            "max_results": {"type": "integer", "default": 50},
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
                            "max_results": {"type": "integer", "default": 20},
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
        raw = self.call(name, **(arguments or {}))
        return self._normalize_tool_result(name, raw)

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
        max_results: int = 50,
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
        return scene_undo()

    def scene_redo(self) -> Dict[str, Any]:
        return scene_redo()

    def scene_focus_on(self, prim_paths: List[str]) -> Dict[str, Any]:
        return focus_on(prim_paths)

    def scene_search_text(self, query: str, max_results: int) -> Dict[str, Any]:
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

        r = resolve_targets(candidate, max_results=50)
        resolved.extend(r.get("affected_paths", []))

    out = []
    seen = set()
    for p in resolved:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out

def resolve_targets(query: str, max_results: int = 50, action_intent: str | None = None) -> Dict[str, Any]:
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

    r = search_text(query, max_results=max_results, action_intent=action_intent)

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
    items = cat.get("items", [])
    return str(len(items))


def _build_search_index(cat: Dict[str, Any]) -> Dict[str, Any]:
    items = cat.get("items", [])

    indexed_items = []
    token_to_item_ids = {}

    for idx, item in enumerate(items):
        fields = [str(item.get(f) or "") for f in SEARCHABLE_TEXT_FIELDS]
        searchable_text = _norm_text(" ".join(fields))

        item_tokens = set(tokenize(searchable_text))
        extra_tokens = set(item.get("tokens", []) or [])
        item_tokens |= set(_norm_text(t) for t in extra_tokens if t)

        indexed_item = {
            "item": item,
            "searchable_text": searchable_text,
            "tokens": item_tokens,
        }
        indexed_items.append(indexed_item)

        for tok in item_tokens:
            token_to_item_ids.setdefault(tok, set()).add(idx)

    return {
        "items": indexed_items,
        "token_to_item_ids": token_to_item_ids,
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
    paths = [r["prim_path"] for r in results if r.get("prim_path")]
    kept = []

    for r in results:
        p = r.get("prim_path")
        if not p:
            continue

        is_descendant = any(other != p and p.startswith(other + "/") for other in paths)
        if not is_descendant:
            kept.append(r)

    return kept

def _norm_text(s: str) -> str:
    return " ".join((s or "").lower().replace("-", " ").replace("_", " ").split())


def _fuzzy_ratio(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, _norm_text(a), _norm_text(b)).ratio()


def _best_token_similarity(query_tokens, item_tokens) -> float:
    if not query_tokens or not item_tokens:
        return 0.0

    total = 0.0
    for qt in query_tokens:
        best = 0.0
        for it in item_tokens:
            sim = _fuzzy_ratio(qt, it)
            if sim > best:
                best = sim
        total += best

    return total / len(query_tokens)


def _phrase_similarity(query: str, item: Dict[str, Any]) -> float:
    fields = []
    for f in SEARCHABLE_TEXT_FIELDS:
        v = item.get(f)
        if v:
            fields.append(str(v))

    if not fields:
        return 0.0

    q = _norm_text(query)
    best = 0.0
    for field in fields:
        sim = _fuzzy_ratio(q, field)
        if sim > best:
            best = sim
    return best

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

def search_text(query: str, max_results: int | None = None, action_intent: str | None = None) -> Dict[str, Any]:
    cat = load_catalog_for_stage()
    if not cat:
        return {"ok": False, "error": "no_catalog", "results": []}

    normalized_query = _norm_text(query)
    q_tokens = set(tokenize(normalized_query))
    if not q_tokens:
        return {"ok": False, "error": "empty_query", "results": []}

    catalog_key = _catalog_cache_key(cat)
    cache_key = (catalog_key, normalized_query, max_results, (action_intent or "").strip().lower())
    cached_result = _SEARCH_RESULT_CACHE.get(cache_key)
    if cached_result is not None:
        return cached_result

    index = _get_search_index(cat)
    indexed_items = index["items"]
    token_to_item_ids = index["token_to_item_ids"]

    candidate_ids = set()

    # First pass: exact token hits from the inverted index
    for qt in q_tokens:
        ids = token_to_item_ids.get(qt)
        if ids:
            candidate_ids |= ids

    # Second pass: fuzzy token lookup against index vocabulary if exact lookup failed
    if not candidate_ids:
        vocab = list(token_to_item_ids.keys())
        for qt in q_tokens:
            for tok in vocab:
                if _fuzzy_ratio(qt, tok) >= 0.80:
                    candidate_ids |= token_to_item_ids[tok]

    # Final fallback: if query is very damaged, scan everything
    if not candidate_ids:
        candidate_ids = set(range(len(indexed_items)))

    scored = []
    for idx in candidate_ids:
        entry = indexed_items[idx]
        item = entry["item"]
        item_tokens = entry["tokens"]
        searchable_text = entry["searchable_text"]

        overlap = len(q_tokens & item_tokens)
        substring_bonus = sum(1 for t in q_tokens if t in searchable_text)

        fuzzy_token_score = _best_token_similarity(q_tokens, item_tokens)
        phrase_score = _phrase_similarity(normalized_query, item)

        # exact matches dominate; fuzzy helps recover typos
        score = (
            overlap * 3.0
            + substring_bonus * 1.5
            + fuzzy_token_score * 2.5
            + phrase_score * 2.0
        )

        if score >= 1.8:
            scored.append((score, item))

    scored.sort(key=lambda x: -x[0])

    top_scored = scored if max_results is None else scored[:max_results]
    results = [
        {
            "prim_path": i["prim_path"],
            "score": s,
            **{f: i.get(f) for f in SEARCHABLE_TEXT_FIELDS},
            "parent_path": i.get("parent_path"),
        }
        for s, i in top_scored
    ]

    results = _prune_descendant_results(results)
    affected_paths = [r["prim_path"] for r in results if r.get("prim_path")]

    grouped: Dict[str, Dict[str, Any]] = {}

    for s, item in top_scored:
        label = (
            item.get("definition")
            or item.get("layout_name")
            or item.get("document_number")
            or item.get("layout_doc_number")
            or item.get("plm_id")
            or "Unnamed"
        )

        group = grouped.setdefault(
            label,
            {
                "label": label,
                "count": 0,
                "top_score": s,
                "prim_paths": [],
                "document_numbers": set(),
                "plm_ids": set(),
            },
        )

        group["count"] += 1
        group["top_score"] = max(group["top_score"], s)

        if len(group["prim_paths"]) < 5 and item.get("prim_path"):
            group["prim_paths"].append(item["prim_path"])

        if item.get("document_number"):
            group["document_numbers"].add(item["document_number"])
        if item.get("plm_id"):
            group["plm_ids"].add(item["plm_id"])

    candidate_groups = []
    for g in grouped.values():
        candidate_groups.append(
            {
                "label": g["label"],
                "count": g["count"],
                "top_score": g["top_score"],
                "top_paths": g["prim_paths"],
                "document_numbers": sorted(g["document_numbers"])[:5],
                "plm_ids": sorted(g["plm_ids"])[:5],
            }
        )

    candidate_groups.sort(key=lambda x: (-x["top_score"], -x["count"], x["label"]))

    classification_info = _classify_search_result(query, candidate_groups, results, action_intent=action_intent)

    classification = classification_info["classification"]
    requires_clarification = classification_info["requires_clarification"]
    recommended_action = classification_info["recommended_action"]
    clarification_text = classification_info["clarification_text"]
    suggestion = classification_info["suggestion"]
    broad_query = classification_info["broad_query"]
    narrowing_hints = classification_info["narrowing_hints"]
    match_count = classification_info["match_count"]
    broad_scope = classification_info["broad_scope"]
    safe_to_apply = classification_info["safe_to_apply"]

    clarification_prompt = None
    if classification == "ambiguous":
        group_names = [g["label"] for g in candidate_groups[:5]]
        clarification_prompt = (
            f"Multiple distinct matches for '{query}': {', '.join(group_names)}. "
            f"Ask the user which one they mean."
        )
    elif classification == "weak_match" and suggestion:
        clarification_prompt = (
            f"The query '{query}' weakly matches '{suggestion}'. "
            f"Ask the user to confirm before applying any action."
        )
    elif classification == "broad_confirm":
        clarification_prompt = (
            f"The query '{query}' matches many results. Ask whether to apply the action to all matches or narrow by type, sector, or parent assembly."
        )
    elif classification == "broad_actionable":
        clarification_prompt = (
            f"The query '{query}' matches many results but forms one coherent set. It is safe to apply low-risk actions such as select to all matches."
        )

    result = {
        "ok": True,
        "query": query,
        "count": len(results),
        "results": results,
        "affected_paths": affected_paths,
        "requires_clarification": requires_clarification,
        "clarification_prompt": clarification_prompt,
        "clarification_text": clarification_text,
        "candidate_groups": candidate_groups[:8],
        "recommended_action": recommended_action,
        "suggestion": suggestion,
        "classification": classification,
        "broad_query": broad_query,
        "narrowing_hints": narrowing_hints,
        "match_count": match_count,
        "broad_scope": broad_scope,
        "safe_to_apply": safe_to_apply,
    }

    if len(_SEARCH_RESULT_CACHE) > 200:
        _SEARCH_RESULT_CACHE.clear()

    _SEARCH_RESULT_CACHE[cache_key] = result
    return result
