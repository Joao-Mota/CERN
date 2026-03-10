from __future__ import annotations

from typing import Any, Dict, List, Optional, Set, Tuple

from pxr import Sdf, Usd, UsdGeom, UsdShade
import omni.usd

from . import state as ops_state


_GHOST_SCOPE_PATH = "/__CERNGhosting"
_GHOST_MATERIAL_PATH = f"{_GHOST_SCOPE_PATH}/GhostMaterial"


def get_stage():
    ctx = omni.usd.get_context()
    return ctx.get_stage()


def select_prim_paths(prim_paths: List[str], replace: bool = True) -> Dict[str, Any]:
    stage = get_stage()
    if stage is None:
        return {"ok": False, "error": "no_stage", "affected_paths": []}

    ctx = omni.usd.get_context()
    sel = ctx.get_selection()

    valid: List[str] = []
    for p in prim_paths:
        try:
            if stage.GetPrimAtPath(p).IsValid():
                valid.append(p)
        except Exception:
            pass

    if replace:
        sel.set_selected_prim_paths(valid, True)
    else:
        cur = sel.get_selected_prim_paths()
        merged = list(dict.fromkeys(list(cur) + valid))
        sel.set_selected_prim_paths(merged, True)

    return {
        "ok": True,
        "count": len(valid),
        "affected_paths": valid,
        "undo_hint": "Selection is non-destructive.",
    }


def _get_session_layer(stage):
    return stage.GetSessionLayer() if stage else None


# -----------------------------
# Visibility helpers
# -----------------------------

def _get_visibility_authored_value(prim) -> Optional[str]:
    try:
        img = UsdGeom.Imageable(prim)
        if not img:
            return None
        attr = img.GetVisibilityAttr()
        if not attr:
            return None
        if attr.HasAuthoredValueOpinion():
            val = attr.Get()
            if val is None:
                return None
            return str(val)
        return None
    except Exception:
        return None


def _set_visibility(prim, value: Optional[str]) -> bool:
    """
    value: "inherited" | "invisible" | None
    None clears authored visibility.
    """
    try:
        img = UsdGeom.Imageable(prim)
        if not img:
            return False
        attr = img.GetVisibilityAttr()
        if value is None:
            attr.Clear()
        else:
            attr.Set(value)
        return True
    except Exception:
        return False


def _capture_visibility_snapshot(stage, paths: List[str]) -> Dict[str, Optional[str]]:
    snap: Dict[str, Optional[str]] = {}
    for p in paths:
        prim = stage.GetPrimAtPath(p)
        if not prim or not prim.IsValid():
            continue
        snap[p] = _get_visibility_authored_value(prim)
    return snap


def _apply_visibility_map(stage, vis_map: Dict[str, Optional[str]]) -> int:
    applied = 0
    session_layer = _get_session_layer(stage)
    if session_layer is None:
        return 0

    with Usd.EditContext(stage, session_layer):
        for p, value in vis_map.items():
            prim = stage.GetPrimAtPath(p)
            if not prim or not prim.IsValid():
                continue
            if _set_visibility(prim, value):
                applied += 1
    return applied


# -----------------------------
# Material binding helpers
# -----------------------------

def _ensure_ghost_material(stage, ghost_opacity: float = 0.08) -> Optional[UsdShade.Material]:
    session_layer = _get_session_layer(stage)
    if session_layer is None:
        return None

    with Usd.EditContext(stage, session_layer):
        scope = stage.GetPrimAtPath(_GHOST_SCOPE_PATH)
        if not scope or not scope.IsValid():
            scope = stage.DefinePrim(_GHOST_SCOPE_PATH, "Scope")

        material_prim = stage.GetPrimAtPath(_GHOST_MATERIAL_PATH)
        if not material_prim or not material_prim.IsValid():
            material = UsdShade.Material.Define(stage, _GHOST_MATERIAL_PATH)

            shader = UsdShade.Shader.Define(stage, f"{_GHOST_MATERIAL_PATH}/PreviewSurface")
            shader.CreateIdAttr("UsdPreviewSurface")
            shader.CreateInput("diffuseColor", Sdf.ValueTypeNames.Color3f).Set((0.7, 0.7, 0.7))
            shader.CreateInput("roughness", Sdf.ValueTypeNames.Float).Set(0.9)
            shader.CreateInput("metallic", Sdf.ValueTypeNames.Float).Set(0.0)
            shader.CreateInput("opacity", Sdf.ValueTypeNames.Float).Set(float(ghost_opacity))
            shader.CreateInput("opacityThreshold", Sdf.ValueTypeNames.Float).Set(0.0)

            material.CreateSurfaceOutput().ConnectToSource(shader.ConnectableAPI(), "surface")
            return material

        # Update opacity if material already exists
        material = UsdShade.Material(material_prim)
        shader_prim = stage.GetPrimAtPath(f"{_GHOST_MATERIAL_PATH}/PreviewSurface")
        if shader_prim and shader_prim.IsValid():
            shader = UsdShade.Shader(shader_prim)
            opacity_input = shader.GetInput("opacity")
            if not opacity_input:
                opacity_input = shader.CreateInput("opacity", Sdf.ValueTypeNames.Float)
            opacity_input.Set(float(ghost_opacity))
        return material


def _get_direct_binding_target_path(prim) -> Optional[str]:
    try:
        rel = prim.GetRelationship("material:binding")
        if rel and rel.HasAuthoredTargets():
            targets = rel.GetTargets()
            if targets:
                return targets[0].pathString
    except Exception:
        pass
    return None


def _capture_material_binding_snapshot(stage, paths: List[str]) -> Dict[str, Optional[str]]:
    snap: Dict[str, Optional[str]] = {}
    for p in paths:
        prim = stage.GetPrimAtPath(p)
        if not prim or not prim.IsValid():
            continue
        snap[p] = _get_direct_binding_target_path(prim)
    return snap


def _apply_material_binding_map(stage, binding_map: Dict[str, Optional[str]]) -> int:
    applied = 0
    session_layer = _get_session_layer(stage)
    if session_layer is None:
        return 0

    with Usd.EditContext(stage, session_layer):
        for p, material_path in binding_map.items():
            prim = stage.GetPrimAtPath(p)
            if not prim or not prim.IsValid():
                continue

            binding_api = UsdShade.MaterialBindingAPI.Apply(prim)

            try:
                if material_path is None:
                    rel = prim.GetRelationship("material:binding")
                    if rel:
                        rel.ClearTargets(True)
                    applied += 1
                else:
                    material_prim = stage.GetPrimAtPath(material_path)
                    if not material_prim or not material_prim.IsValid():
                        continue
                    material = UsdShade.Material(material_prim)
                    binding_api.Bind(
                        material,
                        bindingStrength=UsdShade.Tokens.strongerThanDescendants,
                    )
                    applied += 1
            except Exception:
                pass

    return applied


# -----------------------------
# Path / tree helpers
# -----------------------------

def _valid_existing_paths(stage, paths: List[str]) -> List[str]:
    out: List[str] = []
    seen = set()
    for p in paths or []:
        if not p or p in seen:
            continue
        try:
            prim = stage.GetPrimAtPath(p)
            if prim and prim.IsValid():
                out.append(p)
                seen.add(p)
        except Exception:
            pass
    return out


def _build_keep_trie(root_path: str, keep_paths: List[str]) -> Dict[str, Any]:
    trie: Dict[str, Any] = {}
    rp = root_path if root_path.endswith("/") else root_path + "/"

    def _insert(path: str):
        if path == root_path:
            return
        if not path.startswith(rp):
            return
        rel = path[len(rp):]
        segs = [s for s in rel.split("/") if s]
        node = trie
        for s in segs:
            node = node.setdefault(s, {})
        node["__leaf__"] = True

    for p in keep_paths:
        _insert(p)

    return trie


def _compute_tree_visibility_maps(
    stage,
    keep_paths: List[str],
    root_path: str = "/Root/World",
    non_keep_visibility: str = "invisible",
) -> Tuple[Optional[str], List[str], Dict[str, Optional[str]], Dict[str, Optional[str]]]:
    root_prim = stage.GetPrimAtPath(root_path)
    if not root_prim or not root_prim.IsValid():
        return f"invalid_root_path: {root_path}", [], {}, {}

    keep_paths = _valid_existing_paths(stage, keep_paths)
    if not keep_paths:
        return "empty_keep_paths", [], {}, {}

    trie = _build_keep_trie(root_path, keep_paths)
    if not trie and root_path not in keep_paths:
        return "keep_paths_not_under_root", [], {}, {}

    touched: List[str] = []
    new_map: Dict[str, Optional[str]] = {}

    def _touch(path: str, value: Optional[str]):
        if path not in new_map:
            touched.append(path)
        new_map[path] = value

    def _recurse(parent_prim, node: Dict[str, Any]):
        if "__leaf__" in node:
            return

        for child in parent_prim.GetChildren():
            name = child.GetName()
            cpath = child.GetPath().pathString
            if name in node:
                _touch(cpath, "inherited")
                _recurse(child, node[name])
            else:
                _touch(cpath, non_keep_visibility)

    _touch(root_path, "inherited")
    _recurse(root_prim, trie)

    prev_map = _capture_visibility_snapshot(stage, touched)
    return None, touched, prev_map, new_map


def _compute_non_keep_sibling_paths(
    stage,
    keep_paths: List[str],
    root_path: str = "/Root/World",
) -> Tuple[Optional[str], List[str]]:
    root_prim = stage.GetPrimAtPath(root_path)
    if not root_prim or not root_prim.IsValid():
        return f"invalid_root_path: {root_path}", []

    keep_paths = _valid_existing_paths(stage, keep_paths)
    if not keep_paths:
        return "empty_keep_paths", []

    trie = _build_keep_trie(root_path, keep_paths)
    if not trie and root_path not in keep_paths:
        return "keep_paths_not_under_root", []

    touched: List[str] = []

    def _recurse(parent_prim, node: Dict[str, Any]):
        if "__leaf__" in node:
            return

        for child in parent_prim.GetChildren():
            name = child.GetName()
            cpath = child.GetPath().pathString
            if name in node:
                _recurse(child, node[name])
            else:
                touched.append(cpath)

    _recurse(root_prim, trie)
    return None, touched


# -----------------------------
# State / history helpers
# -----------------------------

def _emit_active_view_changed():
    st = ops_state.get_state()
    ops_state.emit(
        ops_state.VIEW_STATE_CHANGED,
        {"active_view": ops_state.active_view_to_dict(st.active_view)},
    )


def _emit_undo_redo_changed():
    st = ops_state.get_state()
    ops_state.emit(
        ops_state.UNDO_REDO_CHANGED,
        {"undo_count": len(st.undo_stack), "redo_count": len(st.redo_stack)},
    )


def _record_operation(
    *,
    action: str,
    label: str,
    touched_paths: List[str],
    previous_visibility: Dict[str, Optional[str]],
    new_visibility: Dict[str, Optional[str]],
    previous_active_view: Dict[str, Any],
    new_active_view: Dict[str, Any],
) -> None:
    st = ops_state.get_state()
    entry = ops_state.UndoEntry(
        action=action,
        label=label,
        touched_paths=list(touched_paths),
        previous_visibility=dict(previous_visibility),
        new_visibility=dict(new_visibility),
        previous_active_view=dict(previous_active_view),
        new_active_view=dict(new_active_view),
    )
    st.undo_stack.append(entry)
    st.redo_stack.clear()
    _emit_undo_redo_changed()


# -----------------------------
# Scene ops
# -----------------------------

def ghost_except(
    keep_paths: List[str],
    ghost_opacity: float = 0.08,
    root_path: str = "/Root/World",
    source_query: Optional[str] = None,
) -> Dict[str, Any]:
    stage = get_stage()
    if stage is None:
        return {"ok": False, "error": "no_stage"}

    if _get_session_layer(stage) is None:
        return {"ok": False, "error": "no_session_layer"}

    err, ghost_paths = _compute_non_keep_sibling_paths(
        stage=stage,
        keep_paths=keep_paths,
        root_path=root_path,
    )
    if err:
        return {"ok": False, "error": err}

    material = _ensure_ghost_material(stage, ghost_opacity=ghost_opacity)
    if material is None:
        return {"ok": False, "error": "ghost_material_creation_failed"}

    st = ops_state.get_state()
    prev_active_view = ops_state.active_view_to_dict(st.active_view)

    prev_binding_map = _capture_material_binding_snapshot(stage, ghost_paths)
    new_binding_map = {p: _GHOST_MATERIAL_PATH for p in ghost_paths}
    applied = _apply_material_binding_map(stage, new_binding_map)

    new_active_view = {
        "mode": "ghost_except",
        "label": f"Ghost/Focus ({len(keep_paths)} target paths)",
        "root_path": root_path,
        "focus_paths": list(keep_paths),
        "affected_paths": list(ghost_paths),
        "source_query": source_query,
    }
    st.active_view = ops_state.active_view_from_dict(new_active_view)

    _record_operation(
        action="ghost_except",
        label=new_active_view["label"],
        touched_paths=ghost_paths,
        previous_visibility=prev_binding_map,
        new_visibility=new_binding_map,
        previous_active_view=prev_active_view,
        new_active_view=new_active_view,
    )
    _emit_active_view_changed()

    return {
        "ok": True,
        "mode": "ghost_except",
        "root_path": root_path,
        "count": len(keep_paths),
        "affected_paths": list(keep_paths),
        "touched_paths": list(ghost_paths),
        "touched_count": len(ghost_paths),
        "applied_count": applied,
        "ghost_opacity": float(ghost_opacity),
        "undo_hint": "Use cern.scene.undo or cern.scene.reset_view.",
        "note": "Ghosting was applied by temporary material override in the session layer.",
    }


def hide_except(
    keep_paths: List[str],
    root_path: str = "/Root/World",
    source_query: Optional[str] = None,
) -> Dict[str, Any]:
    stage = get_stage()
    if stage is None:
        return {"ok": False, "error": "no_stage"}

    if _get_session_layer(stage) is None:
        return {"ok": False, "error": "no_session_layer"}

    err, touched, prev_map, new_map = _compute_tree_visibility_maps(
        stage=stage,
        keep_paths=keep_paths,
        root_path=root_path,
        non_keep_visibility="invisible",
    )
    if err:
        return {"ok": False, "error": err}

    st = ops_state.get_state()
    prev_active_view = ops_state.active_view_to_dict(st.active_view)
    applied = _apply_visibility_map(stage, new_map)

    new_active_view = {
        "mode": "hide_except",
        "label": f"Show Only ({len(keep_paths)} target paths)",
        "root_path": root_path,
        "focus_paths": list(keep_paths),
        "affected_paths": list(touched),
        "source_query": source_query,
    }
    st.active_view = ops_state.active_view_from_dict(new_active_view)

    _record_operation(
        action="hide_except",
        label=new_active_view["label"],
        touched_paths=touched,
        previous_visibility=prev_map,
        new_visibility=new_map,
        previous_active_view=prev_active_view,
        new_active_view=new_active_view,
    )
    _emit_active_view_changed()

    return {
        "ok": True,
        "mode": "hide_except",
        "root_path": root_path,
        "count": len(keep_paths),
        "affected_paths": list(keep_paths),
        "touched_paths": list(touched),
        "touched_count": len(touched),
        "applied_count": applied,
        "undo_hint": "Use cern.scene.undo or cern.scene.reset_view.",
    }


def reset_view() -> Dict[str, Any]:
    st = ops_state.get_state()

    if st.active_view.mode == "none" and not st.undo_stack:
        return {"ok": True, "cleared_prims": 0, "message": "View already at baseline."}

    stage = get_stage()
    if stage is None:
        return {"ok": False, "error": "no_stage"}

    if _get_session_layer(stage) is None:
        return {"ok": False, "error": "no_session_layer"}

    touched: Set[str] = set()
    for entry in st.undo_stack:
        touched.update(entry.touched_paths)
    if st.active_view.affected_paths:
        touched.update(st.active_view.affected_paths)

    current_touched = _valid_existing_paths(stage, list(touched))
    prev_map = {}

    if st.active_view.mode == "ghost_except":
        prev_map = _capture_material_binding_snapshot(stage, current_touched)
        new_map = {p: None for p in current_touched}
        applied = _apply_material_binding_map(stage, new_map)
    else:
        prev_map = _capture_visibility_snapshot(stage, current_touched)
        new_map = {p: None for p in current_touched}
        applied = _apply_visibility_map(stage, new_map)

    prev_active_view = ops_state.active_view_to_dict(st.active_view)
    new_active_view = ops_state.active_view_to_dict(ops_state.ActiveViewState())

    reset_entry = ops_state.UndoEntry(
        action="reset_view",
        label="Reset View",
        touched_paths=current_touched,
        previous_visibility=prev_map,
        new_visibility=new_map,
        previous_active_view=prev_active_view,
        new_active_view=new_active_view,
    )
    st.undo_stack.append(reset_entry)
    st.redo_stack.clear()
    st.active_view = ops_state.ActiveViewState()

    _emit_undo_redo_changed()
    _emit_active_view_changed()

    return {
        "ok": True,
        "cleared_prims": applied,
        "affected_paths": current_touched,
        "undo_hint": "Use cern.scene.undo to restore the previous view.",
    }


def scene_undo() -> Dict[str, Any]:
    st = ops_state.get_state()
    if not st.undo_stack:
        return {"ok": False, "error": "nothing_to_undo"}

    stage = get_stage()
    if stage is None:
        return {"ok": False, "error": "no_stage"}

    entry = st.undo_stack.pop()

    if entry.action == "ghost_except" or (
        entry.previous_active_view and entry.previous_active_view.get("mode") == "ghost_except"
    ):
        applied = _apply_material_binding_map(stage, entry.previous_visibility)
    else:
        applied = _apply_visibility_map(stage, entry.previous_visibility)

    st.active_view = ops_state.active_view_from_dict(entry.previous_active_view)
    st.redo_stack.append(entry)

    _emit_undo_redo_changed()
    _emit_active_view_changed()

    return {
        "ok": True,
        "action": entry.action,
        "label": entry.label,
        "restored_count": applied,
        "affected_paths": list(entry.touched_paths),
        "undo_hint": "Use cern.scene.redo to reapply.",
    }


def scene_redo() -> Dict[str, Any]:
    st = ops_state.get_state()
    if not st.redo_stack:
        return {"ok": False, "error": "nothing_to_redo"}

    stage = get_stage()
    if stage is None:
        return {"ok": False, "error": "no_stage"}

    entry = st.redo_stack.pop()

    if entry.action == "ghost_except" or (
        entry.new_active_view and entry.new_active_view.get("mode") == "ghost_except"
    ):
        applied = _apply_material_binding_map(stage, entry.new_visibility)
    else:
        applied = _apply_visibility_map(stage, entry.new_visibility)

    st.active_view = ops_state.active_view_from_dict(entry.new_active_view)
    st.undo_stack.append(entry)

    _emit_undo_redo_changed()
    _emit_active_view_changed()

    return {
        "ok": True,
        "action": entry.action,
        "label": entry.label,
        "reapplied_count": applied,
        "affected_paths": list(entry.touched_paths),
        "undo_hint": "Use cern.scene.undo to revert.",
    }
