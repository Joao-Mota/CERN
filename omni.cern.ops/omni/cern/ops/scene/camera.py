from __future__ import annotations

import asyncio
import math
from typing import Any, Dict, List, Optional, Tuple

import omni.kit.app
import omni.kit.viewport.utility
from pxr import Gf, Usd, UsdGeom

CAMERA_ANIMATION_ENABLED = True
_DEFAULT_CAMERA_ANIMATION_FRAMES = 60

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

# ---------------------------------------------------------------------------
# Bounds
# ---------------------------------------------------------------------------

def _compute_prims_bbox_centroid_extents_radius(stage, prim_paths):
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
            mn, mx = Gf.Vec3d(rng.GetMin()), Gf.Vec3d(rng.GetMax())
        except Exception:
            continue
        mins = Gf.Vec3d(min(mins[0], mn[0]), min(mins[1], mn[1]), min(mins[2], mn[2]))
        maxs = Gf.Vec3d(max(maxs[0], mx[0]), max(maxs[1], mx[1]), max(maxs[2], mx[2]))
        found = True
    if not found:
        return None, None, None
    centroid = (mins + maxs) * 0.5
    extents = maxs - mins
    radius = max(extents.GetLength() * 0.5, 1.0)
    return centroid, extents, radius

def _compute_prims_centroid_and_radius(stage, prim_paths):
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
                Gf.Vec3d(min(combined.GetMin()[0], rng.GetMin()[0]), min(combined.GetMin()[1], rng.GetMin()[1]), min(combined.GetMin()[2], rng.GetMin()[2])),
                Gf.Vec3d(max(combined.GetMax()[0], rng.GetMax()[0]), max(combined.GetMax()[1], rng.GetMax()[1]), max(combined.GetMax()[2], rng.GetMax()[2])),
            )
        except Exception:
            continue
    if combined is None or combined.IsEmpty():
        return None, None
    centroid = (combined.GetMin() + combined.GetMax()) * 0.5
    radius = (combined.GetMax() - combined.GetMin()).GetLength() * 0.5
    return centroid, max(radius, 1.0)

def _build_scene_bbox_lists(stage, exclude_paths=None, target_radius=0.0, target_centroid=None):
    return [], []

# ---------------------------------------------------------------------------
# Camera placement — 4 diagonal directions from above, pick closest
# ---------------------------------------------------------------------------

_ELEVATION_DEG = 35.0
_DISTANCE_MULT = 2.0

_CANDIDATE_DIRECTIONS = [
    ("NE",  45.0),
    ("NW", 135.0),
    ("SW", 225.0),
    ("SE", 315.0),
]

def _pick_best_camera_position(centroid, extents, radius,
                                containment_boxes=None, occlusion_boxes=None,
                                current_cam_pos=None):
    cx, cy, cz = float(centroid[0]), float(centroid[1]), float(centroid[2])
    dist = radius * _DISTANCE_MULT
    elev_rad = math.radians(_ELEVATION_DEG)
    cos_e, sin_e = math.cos(elev_rad), math.sin(elev_rad)

    candidates = []
    for label, angle_deg in _CANDIDATE_DIRECTIONS:
        a = math.radians(angle_deg)
        pos = Gf.Vec3d(cx + math.cos(a)*cos_e*dist, cy + math.sin(a)*cos_e*dist, cz + sin_e*dist)
        candidates.append((label, pos))

    if current_cam_pos is not None:
        best_label, best_pos = min(candidates, key=lambda c: (c[1] - current_cam_pos).GetLength())
    else:
        best_label, best_pos = candidates[0]

    print(f"[camera] {best_label}  pos=({best_pos[0]:.0f}, {best_pos[1]:.0f}, {best_pos[2]:.0f})  dist={dist:.0f}  elev={_ELEVATION_DEG}")
    return best_pos

# ---------------------------------------------------------------------------
# Legacy helpers (operations.py compatibility)
# ---------------------------------------------------------------------------

def _compute_target_camera_pose_corner_above(centroid, extents, extra_x=200.0, extra_y=200.0, extra_z=150.0):
    ex, ey, ez = abs(float(extents[0])), abs(float(extents[1])), abs(float(extents[2]))
    return Gf.Vec3d(centroid[0] + ex*0.5 + extra_x, centroid[1] + ey*0.5 + extra_y, centroid[2] + ez + extra_z)

def _compute_target_camera_pose_no_rotation(stage, centroid, radius, current_pos):
    viewport = omni.kit.viewport.utility.get_active_viewport()
    cam_path = viewport.camera_path if viewport else "/OmniverseKit_Persp"
    cam_prim = stage.GetPrimAtPath(cam_path)
    if not cam_prim or not cam_prim.IsValid():
        return None
    xf = UsdGeom.Xformable(cam_prim)
    world = xf.ComputeLocalToWorldTransform(Usd.TimeCode.Default())
    forward = Gf.Vec3d(-world[2][0], -world[2][1], -world[2][2]).GetNormalized()
    cam_pos = Gf.Vec3d(world[3][0], world[3][1], world[3][2])
    to_center = centroid - cam_pos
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
    return cam_pos + forward * (offset_forward - fit_distance)

# ---------------------------------------------------------------------------
# Animation utilities
# ---------------------------------------------------------------------------

def _lerp_vec3(a, b, t):
    return a * (1.0 - t) + b * t

def _smooth_step(t):
    # Smootherstep gives a gentler ease-in/ease-out than the cubic variant.
    return t * t * t * (t * (t * 6.0 - 15.0) + 10.0)

def _lerp_angle_deg(a, b, t):
    delta = ((b - a + 180.0) % 360.0) - 180.0
    return a + delta * t

def _lerp_angles(a, b, t):
    return Gf.Vec3f(
        _lerp_angle_deg(float(a[0]), float(b[0]), t),
        _lerp_angle_deg(float(a[1]), float(b[1]), t),
        _lerp_angle_deg(float(a[2]), float(b[2]), t),
    )

# ---------------------------------------------------------------------------
# Camera pose capture / restore / animation
# ---------------------------------------------------------------------------

def _capture_camera_pose(stage):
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
        tv, rv = t.Get(), r.Get()
        return {"translate": [tv[0], tv[1], tv[2]], "rotateXYZ": [rv[0], rv[1], rv[2]]}
    except Exception:
        return None

def _restore_camera_pose(stage, pose):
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
            for i in range(1, _DEFAULT_CAMERA_ANIMATION_FRAMES + 1):
                t = _smooth_step(i / _DEFAULT_CAMERA_ANIMATION_FRAMES)
                with Usd.EditContext(stage, session_layer):
                    translate_op.Set(_lerp_vec3(start_pos, target_pos, t))
                    if rotate_op is not None and start_rot is not None:
                        rotate_op.Set(_lerp_angles(start_rot, target_rot, t))
                await omni.kit.app.get_app().next_update_async()
        except Exception as e:
            print(f"[_restore_camera_pose] failed: {e}")

    asyncio.ensure_future(_run())

async def _animate_camera_to(stage, camera_path, target_pos, look_at=None, frames=_DEFAULT_CAMERA_ANIMATION_FRAMES):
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

    target_rot = None
    if look_at is not None and rotate_op is not None and start_rot is not None:
        target_rot = _compute_look_at_rotateXYZ(stage, cam_prim, translate_op, rotate_op, target_pos, look_at)

    print(f"[_animate_camera_to] camera={camera_path}")
    print(f"[_animate_camera_to] start_pos={start_pos}  target_pos={target_pos}")
    print(f"[_animate_camera_to] start_rot={start_rot}  target_rot={target_rot}")

    session_layer = stage.GetSessionLayer()
    for i in range(1, frames + 1):
        t = _smooth_step(i / frames)
        with Usd.EditContext(stage, session_layer):
            translate_op.Set(_lerp_vec3(start_pos, target_pos, t))
            if target_rot is not None and start_rot is not None and rotate_op is not None:
                rotate_op.Set(_lerp_angles(start_rot, target_rot, t))
        await omni.kit.app.get_app().next_update_async()

def _compute_look_at_rotateXYZ(stage, cam_prim, translate_op, rotate_op, cam_pos, look_at):
    orig_translate = translate_op.Get()
    orig_rotate = rotate_op.Get()
    session_layer = stage.GetSessionLayer()
    try:
        with Usd.EditContext(stage, session_layer):
            translate_op.Set(cam_pos)
            rotate_op.Set(Gf.Vec3f(0.0, 0.0, 0.0))

        xf = UsdGeom.Xformable(cam_prim)
        world_xform = xf.ComputeLocalToWorldTransform(Usd.TimeCode.Default())

        t_back = Gf.Matrix4d(1.0)
        t_back.SetTranslateOnly(-cam_pos)
        parent_xform = world_xform * t_back
        parent_xform.SetTranslateOnly(Gf.Vec3d(0, 0, 0))

        world_up = Gf.Vec3d(0.0, 0.0, 1.0)
        fwd = look_at - cam_pos
        if abs(Gf.Dot(fwd.GetNormalized(), world_up)) > 0.999:
            world_up = Gf.Vec3d(0.0, 1.0, 0.0)

        look_at_mat = Gf.Matrix4d(1.0)
        look_at_mat.SetLookAt(cam_pos, look_at, world_up)
        cam_world_mat = look_at_mat.GetInverse()

        local_mat = cam_world_mat * parent_xform.GetInverse()
        local_mat.SetTranslateOnly(Gf.Vec3d(0, 0, 0))

        local_mat.Orthonormalize()
        angles = local_mat.ExtractRotation().Decompose(*reversed(Gf.Matrix3d()))
        result = Gf.Vec3f(*reversed(angles))
        print(f"[look_at_matrix] euler_xyz=({result[0]:.2f}, {result[1]:.2f}, {result[2]:.2f})")
        return result
    except Exception as e:
        print(f"[_compute_look_at_rotateXYZ] failed: {e}")
        return None
    finally:
        with Usd.EditContext(stage, session_layer):
            translate_op.Set(orig_translate)
            rotate_op.Set(orig_rotate)
