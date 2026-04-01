from __future__ import annotations

import asyncio
import math
from typing import Any, Dict, List, Optional, Tuple

import omni.kit.app
import omni.kit.viewport.utility
from pxr import Gf, Usd, UsdGeom

CAMERA_ANIMATION_ENABLED = True



# Basic vector / camera helpers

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



# Bounds / centroid / framing helpers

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



# Camera target pose computation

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



# Interpolation / angle helpers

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



# Camera pose capture / restore / animation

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
