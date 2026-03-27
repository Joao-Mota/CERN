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

def _split_path_segments(path: str) -> List[str]:
    return [s for s in (path or "").split("/") if s]


def _is_path_under_root(root_path: str, path: str) -> bool:
    if not root_path or not path:
        return False
    if path == root_path:
        return True
    rp = root_path if root_path.endswith("/") else root_path + "/"
    return path.startswith(rp)


def _common_ancestor_path(paths: List[str]) -> Optional[str]:
    if not paths:
        return None

    split_paths = [_split_path_segments(p) for p in paths if p]
    if not split_paths:
        return None

    prefix: List[str] = []
    for parts in zip(*split_paths):
        if len(set(parts)) != 1:
            break
        prefix.append(parts[0])

    if not prefix:
        return None

    return "/" + "/".join(prefix)


def _split_path_segments(path: str) -> List[str]:
    return [s for s in (path or "").split("/") if s]


def _top_level_root_for_path(path: str) -> Optional[str]:
    segs = _split_path_segments(path)
    if not segs:
        return None
    return "/" + segs[0]

def _is_path_under(root_path: str, path: str) -> bool:
    if path == root_path:
        return True
    rp = root_path if root_path.endswith("/") else root_path + "/"
    return path.startswith(rp)


def _meaningful_top_level_roots(stage) -> List[str]:
    pseudo = stage.GetPseudoRoot()
    roots = []
    for child in pseudo.GetChildren():
        if not child or not child.IsValid():
            continue
        path = child.GetPath().pathString
        if not path or path == "/":
            continue
        roots.append(path)
    return roots


def _infer_scene_scope_root(stage, keep_paths: List[str]) -> Optional[str]:
    valid_keep = _valid_existing_paths(stage, keep_paths)
    if not valid_keep:
        return None

    roots = _meaningful_top_level_roots(stage)
    if not roots:
        return None

    containing_roots = []
    for r in roots:
        if all(_is_path_under(r, p) for p in valid_keep):
            containing_roots.append(r)

    if len(containing_roots) == 1:
        return containing_roots[0]

    if len(roots) == 1:
        return roots[0]

    return None

def _infer_visibility_root_from_keep_paths(stage, keep_paths: List[str]) -> Optional[str]:
    valid_paths = _valid_existing_paths(stage, keep_paths)
    if not valid_paths:
        return None

    prims = [stage.GetPrimAtPath(p) for p in valid_paths]
    prims = [p for p in prims if p and p.IsValid()]
    if not prims:
        return None

    # Build ancestor chains excluding pseudo-root
    chains = []
    for prim in prims:
        chain = []
        cur = prim
        while cur and cur.IsValid():
            path = cur.GetPath().pathString
            if path and path != "/":
                chain.append(path)
            cur = cur.GetParent()
            if not cur or not cur.IsValid():
                break
        chains.append(list(reversed(chain)))  # top-down

    # Common ancestor
    common = []
    for parts in zip(*chains):
        if len(set(parts)) != 1:
            break
        common.append(parts[0])

    if not common:
        return None

    # Start from deepest common ancestor and move upward until
    # there is an actual branching context to hide.
    for candidate in reversed(common):
        prim = stage.GetPrimAtPath(candidate)
        if not prim or not prim.IsValid():
            continue

        children = [c for c in prim.GetChildren() if c and c.IsValid()]
        if len(children) > 1:
            return candidate

    # Fallback: highest real common ancestor
    return common[0] if common else None


def _infer_root_path_from_keep_paths(stage, keep_paths: List[str]) -> Optional[str]:
    valid_paths = _valid_existing_paths(stage, keep_paths)
    if not valid_paths:
        return None

    default_root = get_default_root_path(stage)
    if default_root:
        rp = default_root if default_root.endswith("/") else default_root + "/"
        if all(p == default_root or p.startswith(rp) for p in valid_paths):
            return default_root

    top_levels = sorted({
        _top_level_root_for_path(p)
        for p in valid_paths
        if _top_level_root_for_path(p)
    })

    if len(top_levels) == 1:
        return top_levels[0]

    return None

def hide_except(
    keep_paths: List[str],
    root_path: str = None,
    source_query: Optional[str] = None,
) -> Dict[str, Any]:

    stage = get_stage()
    if stage is None:
        return {"ok": False, "error": "no_stage"}

    valid_keep_paths = _valid_existing_paths(stage, keep_paths)
    if not valid_keep_paths:
        return {
            "ok": False,
            "error": "empty_keep_paths",
            "affected_paths": [],
            "warnings": ["No valid target paths were found."],
            "undo_hint": "No changes were applied.",
        }

    if root_path is None:
        root_path = _infer_scene_scope_root(stage, valid_keep_paths)
    if not root_path:
        return {
            "ok": False,
            "error": "multiple_scene_roots",
            "affected_paths": list(valid_keep_paths),
            "warnings": [
                "The selected objects do not fall under one unique scene root."
            ],
            "undo_hint": "No changes were applied.",
        }

    if _get_session_layer(stage) is None:
        return {"ok": False, "error": "no_session_layer"}

    err, touched, prev_map, new_map = _compute_tree_visibility_maps(
        stage=stage,
        keep_paths=valid_keep_paths,
        root_path=root_path,
        non_keep_visibility="invisible",
    )
    if err:
        return {
            "ok": False,
            "error": err,
            "affected_paths": list(valid_keep_paths),
            "undo_hint": "No changes were applied.",
        }

    st = ops_state.get_state()
    prev_active_view = ops_state.active_view_to_dict(st.active_view)
    applied = _apply_visibility_map(stage, new_map)

    new_active_view = {
        "mode": "hide_except",
        "label": f"Show Only ({len(valid_keep_paths)} target paths)",
        "root_path": root_path,
        "focus_paths": list(valid_keep_paths),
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
    _auto_frame(valid_keep_paths)

    return {
        "ok": True,
        "mode": "hide_except",
        "root_path": root_path,
        "count": len(valid_keep_paths),
        "affected_paths": list(valid_keep_paths),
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

            pose = _capture_camera_pose(stage)
            if not pose:
                return

            current_pos = Gf.Vec3d(*pose["translate"])
            target_pos = _compute_target_camera_pose_no_rotation(stage, centroid, radius, current_pos)
            if target_pos is None:
                return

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

    keep_paths = _valid_existing_paths(stage, keep_paths)
    if not keep_paths:
        return "empty_keep_paths", [], {}, {}

    if root_path is None:
        root_path = _infer_visibility_root_from_keep_paths(stage, keep_paths)
    if not root_path:
        return "no_root_path", [], {}, {}

    root_prim = stage.GetPrimAtPath(root_path)
    if not root_prim or not root_prim.IsValid():
        return f"invalid_root_path: {root_path}", [], {}, {}

    offending_paths = [p for p in keep_paths if not _is_path_under_root(root_path, p)]
    if offending_paths:
        return "keep_paths_not_under_root", [], {}, {}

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
    """Capture current active camera translate + rotateXYZ as a plain dict."""
    try:
        viewport = omni.kit.viewport.utility.get_active_viewport()
        cam_path = viewport.camera_path if viewport else "/OmniverseKit_Persp"

        cam_prim = stage.GetPrimAtPath(cam_path)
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
                Gf.Vec3d(
                    min(combined.GetMin()[0], rng.GetMin()[0]),
                    min(combined.GetMin()[1], rng.GetMin()[1]),
                    min(combined.GetMin()[2], rng.GetMin()[2]),
                ),
                Gf.Vec3d(
                    max(combined.GetMax()[0], rng.GetMax()[0]),
                    max(combined.GetMax()[1], rng.GetMax()[1]),
                    max(combined.GetMax()[2], rng.GetMax()[2]),
                ),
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

def _lerp_angles(a: Gf.Vec3f, b: Gf.Vec3f, t: float) -> Gf.Vec3f:
    """Interpolate euler angles, handling wrap-around on yaw."""
    def _lerp_angle(a, b, t):
        diff = (b - a + 180) % 360 - 180
        return a + diff * t
    return Gf.Vec3f(
        float(a[0] + (b[0] - a[0]) * t),
        float(_lerp_angle(a[1], b[1], t)),
        float(a[2] + (b[2] - a[2]) * t),
    )

def _compute_target_camera_pose_no_rotation(stage, centroid, radius, current_pos):
    viewport = omni.kit.viewport.utility.get_active_viewport()
    cam_path = viewport.camera_path if viewport else "/OmniverseKit_Persp"
    cam_prim = stage.GetPrimAtPath(cam_path)
    if not cam_prim or not cam_prim.IsValid():
        return None

    xf = UsdGeom.Xformable(cam_prim)
    world = xf.ComputeLocalToWorldTransform(Usd.TimeCode.Default())

    cam_pos = Gf.Vec3d(world[3][0], world[3][1], world[3][2])

    right = Gf.Vec3d(world[0][0], world[0][1], world[0][2]).GetNormalized()
    up = Gf.Vec3d(world[1][0], world[1][1], world[1][2]).GetNormalized()
    forward = Gf.Vec3d(-world[2][0], -world[2][1], -world[2][2]).GetNormalized()

    to_center = centroid - cam_pos

    offset_right = to_center * right
    offset_up = to_center * up
    offset_forward = to_center * forward

    horiz_fov_deg = 60.0
    aspect = 16.0 / 9.0

    try:
        if viewport:
            res = getattr(viewport, "resolution", None)
            if res and len(res) >= 2 and float(res[1]) > 0:
                aspect = float(res[0]) / float(res[1])
    except Exception:
        pass

    try:
        cam = UsdGeom.Camera(cam_prim)
        if cam:
            focal = float(cam.GetFocalLengthAttr().Get() or 50.0)
            horiz_ap = float(cam.GetHorizontalApertureAttr().Get() or 20.955)
            horiz_fov_deg = math.degrees(2.0 * math.atan((horiz_ap * 0.5) / focal))
    except Exception:
        pass

    horiz_fov = math.radians(max(1.0, horiz_fov_deg))
    vert_fov = 2.0 * math.atan(math.tan(horiz_fov * 0.5) / max(aspect, 1e-6))
    limiting_fov = min(horiz_fov, vert_fov)

    fit_distance = (radius * 1.10) / max(math.tan(limiting_fov * 0.5), 1e-6)
    
    target_pos = (
        cam_pos
        + right * offset_right
        + up * offset_up
        + forward * (offset_forward - fit_distance)
    )

    return target_pos


def _look_at_rotation(cam_pos: Gf.Vec3d, target: Gf.Vec3d) -> Gf.Vec3f:
    """Compute rotateXYZ angles so the camera at cam_pos looks at target."""
    direction = (target - cam_pos).GetNormalized()
    pitch = math.degrees(math.asin(-direction[1]))
    yaw = math.degrees(math.atan2(direction[0], direction[2]))
    return Gf.Vec3f(float(pitch), float(yaw), 0.0)


async def _animate_camera_to(stage, target_pos, look_at=None, frames: int = 40):
    cam_prim = stage.GetPrimAtPath("/OmniverseKit_Persp")
    if not cam_prim or not cam_prim.IsValid():
        return

    xf = UsdGeom.Xformable(cam_prim)
    ops_list = {op.GetOpName(): op for op in xf.GetOrderedXformOps()}

    translate_op = ops_list.get("xformOp:translate")
    rotate_op = ops_list.get("xformOp:rotateXYZ")
    if translate_op is None:
        return

    start_pos = Gf.Vec3d(translate_op.Get())
    start_rot = Gf.Vec3f(rotate_op.Get()) if rotate_op else None
    target_rot = _look_at_rotation(target_pos, look_at) if (look_at is not None and rotate_op) else None

    session_layer = stage.GetSessionLayer()

    for i in range(1, frames + 1):
        t = _smooth_step(i / frames)
        new_pos = _lerp_vec3(start_pos, target_pos, t)
        with Usd.EditContext(stage, session_layer):
            translate_op.Set(new_pos)
            if target_rot and start_rot and rotate_op:
                new_rot = _lerp_angles(start_rot, target_rot, t)
                rotate_op.Set(new_rot)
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

            pose = _capture_camera_pose(stage)
            if not pose:
                return

            current_pos = Gf.Vec3d(*pose["translate"])
            target_pos = _compute_target_camera_pose_no_rotation(stage, centroid, radius, current_pos)
            if target_pos is None:
                return

            await _animate_camera_to(stage, target_pos)

            st = ops_state.get_state()
            if st.undo_stack:
                st.undo_stack[-1].camera_pose_after = _capture_camera_pose(stage)
        except Exception as e:
            print(f"[auto_frame] failed: {e}")
    asyncio.ensure_future(_run())

def set_camera_animation_enabled(enabled: bool) -> None:
    global CAMERA_ANIMATION_ENABLED
    CAMERA_ANIMATION_ENABLED = bool(enabled)

def get_camera_animation_enabled() -> bool:
    return CAMERA_ANIMATION_ENABLED
