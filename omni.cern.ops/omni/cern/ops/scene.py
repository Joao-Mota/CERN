from __future__ import annotations
from typing import Any, Dict, List, Optional, Set, Tuple
from pxr import Usd, UsdGeom, Gf
import omni.usd
from . import state as ops_state
import math
import asyncio
import omni.kit.app
import omni.kit.viewport.utility
from .paths import get_default_root_path

CAMERA_ANIMATION_ENABLED = True

# Scene operations

def hide_except(
    keep_paths: List[str],
    root_path: str = None,
    source_query: Optional[str] = None,
) -> Dict[str, Any]:

    stage = get_stage()
    if stage is None:
        return {"ok": False, "error": "no_stage"}
    
    if root_path is None:
        root_path = get_default_root_path(stage)
    if not root_path:
        return {"ok": False, "error": "no_root_path"}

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

    _cam_pose_before = _capture_camera_pose(stage)
    _record_operation(
        action="hide_except",
        label=new_active_view["label"],
        touched_paths=touched,
        previous_visibility=prev_map,
        new_visibility=new_map,
        previous_active_view=prev_active_view,
        new_active_view=new_active_view,
        camera_pose_before=_cam_pose_before,
    )
    _emit_active_view_changed()
    _auto_frame(keep_paths)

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

    prev_map = _capture_visibility_snapshot(stage, current_touched)
    new_map = {p: None for p in current_touched}
    applied = _apply_visibility_map(stage, new_map)
    _clear_all_session_visibility(stage)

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
    st.active_workset = None

    _emit_undo_redo_changed()
    _emit_active_view_changed()
    first_pose = next(
        (e.camera_pose_before for e in st.undo_stack if e.camera_pose_before),
        reset_entry.camera_pose_before,
    )
    if first_pose:
        _restore_camera_pose(stage, first_pose)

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

    applied = _apply_visibility_map(stage, entry.previous_visibility)
    if all(v is None for v in entry.previous_visibility.values()):
        _clear_all_session_visibility(stage)

    st.active_view = ops_state.active_view_from_dict(entry.previous_active_view)
    st.redo_stack.append(entry)
    st.active_workset = None

    _emit_undo_redo_changed()
    _emit_active_view_changed()
    if entry.camera_pose_before:
        _restore_camera_pose(stage, entry.camera_pose_before)

    return {
        "ok": True,
        "action": entry.action,
        "label": entry.label,
        "restored_count": applied,
        "affected_paths": list(entry.touched_paths),
        "undo_hint": "Use cern.scene.redo to reapply.",
    }

def focus_on(prim_paths: List[str]) -> Dict[str, Any]:
    async def _run():
        try:
            stage = get_stage()
            if stage is None:
                return
            centroid, radius = _compute_prims_centroid_and_radius(stage, prim_paths)
            if centroid is None:
                return
            
            current_rot = None
            try:
                import omni.kit.viewport.utility
                viewport = omni.kit.viewport.utility.get_active_viewport()
                cam_prim = stage.GetPrimAtPath(viewport.camera_path)
                xform = UsdGeom.Xformable(cam_prim)
                for op in xform.GetOrderedXformOps():
                    if "rotateXYZ" in op.GetOpName():
                        v = op.Get()
                        current_rot = (v[0], v[1])
                        break
            except Exception:
                pass

            target_pos = _compute_target_camera_pose(centroid, radius, current_rot)
            await _animate_camera_to(stage, target_pos)
        except Exception:
            pass
    asyncio.ensure_future(_run())
    return {"ok": True, "framed_count": len(prim_paths)}


def scene_redo() -> Dict[str, Any]:
    st = ops_state.get_state()
    if not st.redo_stack:
        return {"ok": False, "error": "nothing_to_redo"}

    stage = get_stage()
    if stage is None:
        return {"ok": False, "error": "no_stage"}

    entry = st.redo_stack.pop()

    applied = _apply_visibility_map(stage, entry.new_visibility)

    st.active_view = ops_state.active_view_from_dict(entry.new_active_view)
    st.undo_stack.append(entry)

    _emit_undo_redo_changed()
    _emit_active_view_changed()
    if entry.camera_pose_after:
        _restore_camera_pose(stage, entry.camera_pose_after)

    return {
        "ok": True,
        "action": entry.action,
        "label": entry.label,
        "reapplied_count": applied,
        "affected_paths": list(entry.touched_paths),
        "undo_hint": "Use cern.scene.undo to revert.",
    }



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

def _clear_all_session_visibility(stage) -> None:
    """
    Directly removes every authored visibility opinion from the session layer
    so the viewport eye icon is never blocked by a leftover session opinion.
    """
    session_layer = _get_session_layer(stage)
    if session_layer is None:
        return
    paths_to_clear = []
    for spec in session_layer.rootPrims:
        _collect_specs_with_visibility(spec, paths_to_clear)
    with Usd.EditContext(stage, session_layer):
        for p in paths_to_clear:
            prim = stage.GetPrimAtPath(p)
            if prim and prim.IsValid():
                img = UsdGeom.Imageable(prim)
                if img:
                    img.GetVisibilityAttr().Clear()

def _collect_specs_with_visibility(spec, result: list) -> None:
    if "visibility" in spec.attributes:
        result.append(spec.path)
    for child in spec.nameChildren:
        _collect_specs_with_visibility(child, result)


# Visibility helpers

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

def auto_focus_on_load():
    """Move camera to frame the default prim using current camera orientation."""
    async def _run():
        app = omni.kit.app.get_app()
        for _ in range(10):
            await app.next_update_async()
        
        try:
            stage = get_stage()
            if stage is None:
                return
            default_prim = stage.GetDefaultPrim()
            if not default_prim.IsValid():
                return

            viewport = omni.kit.viewport.utility.get_active_viewport()
            cam_prim = stage.GetPrimAtPath(viewport.camera_path)
            if not cam_prim or not cam_prim.IsValid():
                print("[omni.cern.ops] auto-focus: camera prim not ready")
                return

            xf = UsdGeom.Xformable(cam_prim)
            world_transform = xf.ComputeLocalToWorldTransform(Usd.TimeCode.Default())
            forward = Gf.Vec3d(
                -world_transform[2][0],
                -world_transform[2][1],
                -world_transform[2][2],
            ).GetNormalized()

            centroid, radius = _compute_prims_centroid_and_radius(stage, [str(default_prim.GetPath())])
            if centroid is None:
                return

            distance = radius * 2.5
            new_pos = Gf.Vec3d(
                centroid[0] - forward[0] * distance,
                centroid[1] - forward[1] * distance,
                centroid[2] - forward[2] * distance,
            )

            ops_list = {op.GetOpName(): op for op in xf.GetOrderedXformOps()}
            translate_op = ops_list.get("xformOp:translate")
            if translate_op is None:
                return

            session_layer = stage.GetSessionLayer()
            with Usd.EditContext(stage, session_layer):
                translate_op.Set(new_pos)

            print(f"[omni.cern.ops] auto-focused on {default_prim.GetPath()}")
        except Exception as e:
            print(f"[omni.cern.ops] auto-focus failed: {e}")

    import asyncio
    asyncio.ensure_future(_run())



# Path / tree helpers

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
    root_path: str = None,
    non_keep_visibility: str = "invisible",
) -> Tuple[Optional[str], List[str], Dict[str, Optional[str]], Dict[str, Optional[str]]]:
    
    if root_path is None:
        root_path = get_default_root_path(stage)
    if not root_path:
        return "no_root_path", [], {}, {}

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



# State / history helpers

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
    camera_pose_before: Optional[dict] = None,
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
        camera_pose_before=camera_pose_before,
    )
    st.undo_stack.append(entry)
    st.redo_stack.clear()
    _emit_undo_redo_changed()



# Camera

def setCAMERA_ANIMATION_ENABLED(enabled: bool) -> None:
    global CAMERA_ANIMATION_ENABLED
    CAMERA_ANIMATION_ENABLED = bool(enabled)

def getCAMERA_ANIMATION_ENABLED() -> bool:
    return CAMERA_ANIMATION_ENABLED

def _capture_camera_pose(stage) -> Optional[dict]:
    """Capture current camera translate + rotateXYZ as a plain dict."""
    try:
        cam_prim = stage.GetPrimAtPath("/OmniverseKit_Persp")
        if not cam_prim or not cam_prim.IsValid():
            return None
        ops_list = {op.GetOpName(): op for op in UsdGeom.Xformable(cam_prim).GetOrderedXformOps()}
        t = ops_list.get("xformOp:translate")
        r = ops_list.get("xformOp:rotateXYZ")
        if t is None or r is None:
            return None
        tv = t.Get()
        rv = r.Get()
        return {"translate": [tv[0], tv[1], tv[2]], "rotateXYZ": [rv[0], rv[1], rv[2]]}
    except Exception:
        return None

def _restore_camera_pose(stage, pose: dict) -> None:
    """Animate camera back to a previously captured pose."""
    if not pose or not CAMERA_ANIMATION_ENABLED:
        return
    target_pos = Gf.Vec3d(*pose["translate"])
    async def _run():
        try:
            await _animate_camera_to(stage, target_pos)
        except Exception:
            pass
    asyncio.ensure_future(_run())

def _compute_prims_centroid_and_radius(stage, prim_paths: List[str]):
    """Returns (centroid: Gf.Vec3d, radius: float) for the bounding box of prim_paths."""
    bbox_cache = UsdGeom.BBoxCache(0, ["default", "render"])
    combined = None
    for p in prim_paths:
        prim = stage.GetPrimAtPath(p)
        if not prim or not prim.IsValid():
            continue
        try:
            bbox = bbox_cache.ComputeWorldBound(prim)
            rng = bbox.GetRange()
            if rng.IsEmpty():
                continue
            combined = rng if combined is None else Gf.Range3d(
                Gf.Vec3d(min(combined.GetMin()[i], rng.GetMin()[i]) for i in range(3)),
                Gf.Vec3d(max(combined.GetMax()[i], rng.GetMax()[i]) for i in range(3)),
            )
        except Exception:
            continue

    if combined is None or combined.IsEmpty():
        return None, None

    centroid = (combined.GetMin() + combined.GetMax()) * 0.5
    radius = (combined.GetMax() - combined.GetMin()).GetLength() * 0.5
    return centroid, max(radius, 1.0)

def _smooth_step(t: float) -> float:
    """Smooth ease-in-out curve: 3t^2 - 2t^3"""
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)

def _lerp_vec3(a, b, t):
    return Gf.Vec3d(
        a[0] + (b[0] - a[0]) * t,
        a[1] + (b[1] - a[1]) * t,
        a[2] + (b[2] - a[2]) * t,
    )

def _compute_target_camera_pose(centroid, radius, current_rot=None):
    """
    Compute camera position to frame centroid at 2.5x radius distance.
    Preserves current camera rotation if provided.
    """
    distance = radius * 2.5

    if current_rot is not None:
        rot_x = math.radians(current_rot[0])
        rot_y = math.radians(current_rot[1])
    else:
        rot_x = math.radians(-20.0)
        rot_y = math.radians(30.0)

    dx = distance * math.cos(rot_x) * math.sin(rot_y)
    dy = -distance * math.sin(rot_x)
    dz = distance * math.cos(rot_x) * math.cos(rot_y)

    position = Gf.Vec3d(
        centroid[0] + dx,
        centroid[1] + dy,
        centroid[2] + dz,
    )
    return position


async def _animate_camera_to(stage, target_pos, frames: int = 40):
    """Animate the camera position only, preserving current rotation."""
    cam_prim = stage.GetPrimAtPath("/OmniverseKit_Persp")
    if not cam_prim or not cam_prim.IsValid():
        return

    xf = UsdGeom.Xformable(cam_prim)
    ops_list = {op.GetOpName(): op for op in xf.GetOrderedXformOps()}

    translate_op = ops_list.get("xformOp:translate")
    if translate_op is None:
        return

    start_pos = Gf.Vec3d(translate_op.Get())
    session_layer = stage.GetSessionLayer()

    for i in range(1, frames + 1):
        t = _smooth_step(i / frames)
        new_pos = _lerp_vec3(start_pos, target_pos, t)
        with Usd.EditContext(stage, session_layer):
            translate_op.Set(new_pos)
        await omni.kit.app.get_app().next_update_async()


def _auto_frame(prim_paths: List[str]) -> None:
    """Silently animate camera to frame prim_paths after a scene op."""
    async def _run():
        try:
            if not CAMERA_ANIMATION_ENABLED:
                return
            stage = get_stage()
            if stage is None:
                return
            centroid, radius = _compute_prims_centroid_and_radius(stage, prim_paths)
            if centroid is None:
                return
            target_pos = _compute_target_camera_pose(centroid, radius)
            await _animate_camera_to(stage, target_pos)

            st = ops_state.get_state()
            if st.undo_stack:
                st.undo_stack[-1].camera_pose_after = _capture_camera_pose(stage)
        except Exception:
            pass
    asyncio.ensure_future(_run())

def set_camera_animation_enabled(enabled: bool) -> None:
    global CAMERA_ANIMATION_ENABLED
    CAMERA_ANIMATION_ENABLED = bool(enabled)

def get_camera_animation_enabled() -> bool:
    return CAMERA_ANIMATION_ENABLED
