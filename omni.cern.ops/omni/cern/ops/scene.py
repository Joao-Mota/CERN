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

import asyncio
import math
from typing import Any, Dict, List, Optional, Tuple

from pxr import Gf, Usd, UsdGeom
import omni.kit.app
import omni.kit.viewport.utility


def _normalize_vec3(v: Gf.Vec3d) -> Gf.Vec3d:
    l = v.GetLength()
    if l < 1e-8:
        return Gf.Vec3d(0.0, 0.0, 1.0)
    return v / l


def _get_active_camera_path(stage) -> str:
    try:
        viewport = omni.kit.viewport.utility.get_active_viewport()
        if viewport and getattr(viewport, "camera_path", None):
            cam_path = str(viewport.camera_path)
            prim = stage.GetPrimAtPath(cam_path)
            if prim and prim.IsValid():
                return cam_path
    except Exception:
        pass
    return "/OmniverseKit_Persp"


def _get_viewport_aspect() -> float:
    try:
        viewport = omni.kit.viewport.utility.get_active_viewport()
        if viewport:
            res = getattr(viewport, "resolution", None)
            if res and len(res) >= 2 and float(res[1]) > 0:
                return float(res[0]) / float(res[1])
    except Exception:
        pass
    return 16.0 / 9.0


def _get_camera_horizontal_fov_deg(stage, camera_path: str) -> float:
    cam_prim = stage.GetPrimAtPath(camera_path)
    if not cam_prim or not cam_prim.IsValid():
        return 60.0

    try:
        cam = UsdGeom.Camera(cam_prim)
        focal = float(cam.GetFocalLengthAttr().Get() or 50.0)
        horiz_ap = float(cam.GetHorizontalApertureAttr().Get() or 20.955)
        return math.degrees(2.0 * math.atan((horiz_ap * 0.5) / max(focal, 1e-6)))
    except Exception:
        return 60.0


def _compute_prims_bbox_centroid_extents_radius(
    stage, prim_paths: List[str]
) -> Tuple[Optional[Gf.Vec3d], Optional[Gf.Vec3d], Optional[float]]:
    bbox_cache = UsdGeom.BBoxCache(
        Usd.TimeCode.Default(),
        includedPurposes=[UsdGeom.Tokens.default_, UsdGeom.Tokens.render, UsdGeom.Tokens.proxy],
        useExtentsHint=True,
    )

    mins = Gf.Vec3d(float("inf"), float("inf"), float("inf"))
    maxs = Gf.Vec3d(float("-inf"), float("-inf"), float("-inf"))
    found = False

    for path in prim_paths:
        prim = stage.GetPrimAtPath(path)
        if not prim or not prim.IsValid():
            continue

        try:
            world_bbox = bbox_cache.ComputeWorldBound(prim)
            rng = world_bbox.ComputeAlignedBox()
            mn = Gf.Vec3d(rng.GetMin())
            mx = Gf.Vec3d(rng.GetMax())
        except Exception:
            continue

        mins = Gf.Vec3d(
            min(mins[0], mn[0]),
            min(mins[1], mn[1]),
            min(mins[2], mn[2]),
        )
        maxs = Gf.Vec3d(
            max(maxs[0], mx[0]),
            max(maxs[1], mx[1]),
            max(maxs[2], mx[2]),
        )
        found = True

    if not found:
        return None, None, None

    centroid = (mins + maxs) * 0.5
    extents = maxs - mins
    radius = max(extents.GetLength() * 0.5, 1.0)

    return centroid, extents, radius


def _choose_view_direction_from_bbox(extents: Gf.Vec3d) -> Gf.Vec3d:
    ex, ey, ez = abs(float(extents[0])), abs(float(extents[1])), abs(float(extents[2]))
    dims = sorted([ex, ey, ez], reverse=True)
    largest = dims[0]
    middle = dims[1]
    smallest = dims[2]

    # Elongated: prefer a 3/4 side view with slight elevation.
    if middle > 1e-6 and largest / middle > 2.5:
        d = Gf.Vec3d(0.8, 0.6, 0.25)

    # Flat-ish: slightly frontal but not perfectly face-on.
    elif smallest > 1e-6 and middle / smallest > 2.5:
        d = Gf.Vec3d(0.6, 0.6, 0.9)

    # Compact: classic isometric-ish diagonal.
    else:
        d = Gf.Vec3d(1.0, 1.0, 0.35)

    return _normalize_vec3(d)


def _compute_target_camera_pose_with_view_direction(
    centroid: Gf.Vec3d,
    radius: float,
    view_dir: Gf.Vec3d,
    fov_deg: float = 60.0,
    aspect: float = 16.0 / 9.0,
    margin: float = 1.15,
) -> Gf.Vec3d:
    horiz_fov = math.radians(max(1.0, fov_deg))
    vert_fov = 2.0 * math.atan(math.tan(horiz_fov * 0.5) / max(aspect, 1e-6))
    limiting_fov = min(horiz_fov, vert_fov)

    fit_distance = (radius * margin) / max(math.tan(limiting_fov * 0.5), 1e-6)

    d = _normalize_vec3(view_dir)
    return centroid - d * fit_distance


def _lerp_vec3(a, b, t: float):
    return a * (1.0 - t) + b * t


def _smooth_step(t: float) -> float:
    return t * t * (3.0 - 2.0 * t)


def _lerp_angle_deg(a: float, b: float, t: float) -> float:
    delta = ((b - a + 180.0) % 360.0) - 180.0
    return a + delta * t


def _lerp_angles(a: Gf.Vec3f, b: Gf.Vec3f, t: float) -> Gf.Vec3f:
    return Gf.Vec3f(
        _lerp_angle_deg(float(a[0]), float(b[0]), t),
        _lerp_angle_deg(float(a[1]), float(b[1]), t),
        _lerp_angle_deg(float(a[2]), float(b[2]), t),
    )

def _wrap_deg(a: float) -> float:
    return ((a + 180.0) % 360.0) - 180.0


def _look_at_rotation_keep_y_use_xz(
    camera_pos: Gf.Vec3d,
    target_pos: Gf.Vec3d,
    current_rot: Gf.Vec3f,
) -> Gf.Vec3f:
    d = target_pos - camera_pos
    if d.GetLength() < 1e-6:
        return current_rot

    dx, dy, dz = float(d[0]), float(d[1]), float(d[2])

    # horizontal heading in XY -> Z rotation
    z_rot = _wrap_deg(math.degrees(math.atan2(dx, dy)) - 110.0)

    # vertical tilt -> X rotation
    horiz = math.sqrt(dx * dx + dy * dy)
    x_rot = -math.degrees(math.atan2(dz, max(horiz, 1e-6)))

    # keep Y fixed
    y_rot = float(current_rot[1])

    return Gf.Vec3f(
        _wrap_deg(float(x_rot)),
        float(y_rot),
        z_rot,
    )

def _compute_target_camera_pose_corner_above(
    centroid: Gf.Vec3d,
    extents: Gf.Vec3d,
    extra_x: float = 200.0,
    extra_y: float = 200.0,
    extra_z: float = 150.0,
) -> Gf.Vec3d:
    ex, ey, ez = abs(float(extents[0])), abs(float(extents[1])), abs(float(extents[2]))

    return Gf.Vec3d(
        centroid[0] + ex * 0.5 + extra_x,
        centroid[1] + ey * 0.5 + extra_y,
        centroid[2] + ez + extra_z,
    )

def focus_on(prim_paths: List[str]) -> Dict[str, Any]:
    stage = get_stage()
    if stage is None:
        return {"ok": False, "warnings": ["No stage available."], "affected_paths": []}

    centroid, extents, radius = _compute_prims_bbox_centroid_extents_radius(stage, prim_paths)
    if centroid is None or extents is None or radius is None:
        return {
            "ok": False,
            "warnings": ["Could not compute bounds for the requested objects."],
            "affected_paths": list(prim_paths or []),
        }

    async def _run():
        try:
            camera_path = _get_active_camera_path(stage)

            target_pos = _compute_target_camera_pose_corner_above(
                centroid=centroid,
                extents=extents,
                extra_x=500.0,
                extra_y=500.0,
                extra_z=350.0,
            )

            print(
                f"[focus_on] camera={camera_path} centroid={centroid} "
                f"extents={extents} radius={radius:.3f} target_pos={target_pos}"
            )

            await _animate_camera_to(stage, camera_path, target_pos, look_at=centroid)

        except Exception as e:
            import traceback
            print(f"[focus_on] failed: {e}")
            traceback.print_exc()

    asyncio.ensure_future(_run())
    return {"ok": True, "framed_count": len(prim_paths), "affected_paths": list(prim_paths or [])}


def _compute_target_camera_pose_elevated_oblique(
    stage,
    camera_path: str,
    centroid: Gf.Vec3d,
    extents: Gf.Vec3d,
    up_factor: float = 1.2,
    up_extra: float = 200.0,
    backoff_factor: float = 1.8,
    backoff_extra: float = 300.0,
) -> Gf.Vec3d:
    cam_prim = stage.GetPrimAtPath(camera_path)
    if not cam_prim or not cam_prim.IsValid():
        return centroid + Gf.Vec3d(500.0, 500.0, 500.0)

    xf = UsdGeom.Xformable(cam_prim)
    world = xf.ComputeLocalToWorldTransform(Usd.TimeCode.Default())
    cam_pos = Gf.Vec3d(world[3][0], world[3][1], world[3][2])

    ex, ey, ez = abs(float(extents[0])), abs(float(extents[1])), abs(float(extents[2]))

    # Horizontal direction from target center toward current camera, projected to XY.
    horiz_dir = Gf.Vec3d(cam_pos[0] - centroid[0], cam_pos[1] - centroid[1], 0.0)
    if horiz_dir.GetLength() < 1e-6:
        horiz_dir = Gf.Vec3d(1.0, 1.0, 0.0)

    horiz_dir.Normalize()

    horiz_radius = 0.5 * math.sqrt(ex * ex + ey * ey)
    lift = ez * up_factor + up_extra
    backoff = horiz_radius * backoff_factor + backoff_extra

    target_pos = Gf.Vec3d(
        centroid[0] + horiz_dir[0] * backoff,
        centroid[1] + horiz_dir[1] * backoff,
        centroid[2] + lift,
    )

    return target_pos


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
    if not pose or not CAMERA_ANIMATION_ENABLED:
        return

    target_pos = Gf.Vec3d(*pose["translate"])
    target_rot = Gf.Vec3f(*pose["rotateXYZ"])
    camera_path = _get_active_camera_path(stage)

    async def _run():
        try:
            cam_prim = stage.GetPrimAtPath(camera_path)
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
            session_layer = stage.GetSessionLayer()

            for i in range(1, 41):
                t = _smooth_step(i / 40.0)
                new_pos = _lerp_vec3(start_pos, target_pos, t)
                with Usd.EditContext(stage, session_layer):
                    translate_op.Set(new_pos)
                    if rotate_op is not None and start_rot is not None:
                        rotate_op.Set(_lerp_angles(start_rot, target_rot, t))
                await omni.kit.app.get_app().next_update_async()
        except Exception as e:
            print(f"[_restore_camera_pose] failed: {e}")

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

async def _animate_camera_to(stage, camera_path: str, target_pos, look_at=None, frames: int = 40):
    cam_prim = stage.GetPrimAtPath(camera_path)
    if not cam_prim or not cam_prim.IsValid():
        print(f"[_animate_camera_to] invalid camera prim: {camera_path}")
        return

    xf = UsdGeom.Xformable(cam_prim)
    ops = xf.GetOrderedXformOps()
    print(f"[_animate_camera_to] camera={camera_path} ops={[op.GetOpName() for op in ops]}")

    ops_list = {op.GetOpName(): op for op in ops}
    translate_op = ops_list.get("xformOp:translate")
    rotate_op = ops_list.get("xformOp:rotateXYZ")

    if translate_op is None:
        print(f"[_animate_camera_to] missing xformOp:translate on {camera_path}")
        return

    start_pos = Gf.Vec3d(translate_op.Get())
    start_rot = Gf.Vec3f(rotate_op.Get()) if rotate_op else None
    target_rot = (
        _look_at_rotation_keep_y_use_xz(target_pos, look_at, start_rot)
        if (look_at is not None and rotate_op and start_rot is not None)
        else None
    )

    print(f"[_animate_camera_to] start_pos={start_pos} target_pos={target_pos}")
    print(f"[_animate_camera_to] start_rot={start_rot} target_rot={target_rot}")

    session_layer = stage.GetSessionLayer()

    for i in range(1, frames + 1):
        t = _smooth_step(i / frames)
        new_pos = _lerp_vec3(start_pos, target_pos, t)

        with Usd.EditContext(stage, session_layer):
            translate_op.Set(new_pos)
            if target_rot is not None and start_rot is not None and rotate_op is not None:
                new_rot = _lerp_angles(start_rot, target_rot, t)
                rotate_op.Set(new_rot)

        await omni.kit.app.get_app().next_update_async()


def _auto_frame(prim_paths: List[str]) -> None:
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

            camera_path = _get_active_camera_path(stage)
            await _animate_camera_to(stage, camera_path, target_pos)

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
