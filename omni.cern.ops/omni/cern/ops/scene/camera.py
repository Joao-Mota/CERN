from __future__ import annotations

import asyncio
import math
from typing import Any, Dict, List, Optional, Tuple

import omni.kit.app
import omni.kit.viewport.utility
from pxr import Gf, Usd, UsdGeom

CAMERA_ANIMATION_ENABLED = True


# ---------------------------------------------------------------------------
# Basic vector / camera helpers
# ---------------------------------------------------------------------------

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
# Bounds helpers
# ---------------------------------------------------------------------------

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

        mins = Gf.Vec3d(min(mins[0], mn[0]), min(mins[1], mn[1]), min(mins[2], mn[2]))
        maxs = Gf.Vec3d(max(maxs[0], mx[0]), max(maxs[1], mx[1]), max(maxs[2], mx[2]))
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


# ---------------------------------------------------------------------------
# Scene geometry helpers — containment + large-occluder check
# ---------------------------------------------------------------------------

def _build_scene_bbox_lists(
    stage,
    exclude_paths: List[str],
    target_radius: float,
    target_centroid: Optional[Gf.Vec3d] = None,
) -> Tuple[List[Gf.Range3d], List[Gf.Range3d]]:
    """
    Collect nearby mesh AABBs for two purposes:

      containment_boxes — reject camera positions that are inside geometry.
                          All reasonably-sized nearby meshes.

      occluder_boxes    — a small set of the LARGEST nearby meshes, used for
                          a simple centroid-ray occlusion check.  Only large
                          objects are included because their AABBs are a
                          reasonable approximation of their actual shape.
                          Small mesh AABBs wildly overestimate and cause
                          false occlusion hits.
    """
    exclude_set = set(exclude_paths)
    bbox_cache = UsdGeom.BBoxCache(
        Usd.TimeCode.Default(),
        includedPurposes=[UsdGeom.Tokens.default_, UsdGeom.Tokens.render],
        useExtentsHint=True,
    )

    MIN_BOX_DIAGONAL = max(target_radius * 0.05, 1.0)
    MAX_BOX_DIAGONAL = target_radius * 30.0
    MAX_PRIMS = 2000
    MAX_DISTANCE = target_radius * 5.0

    # Occluder threshold: only boxes at least this large can block the view.
    # Using 30% of target radius means only objects comparable in size to the
    # target (or larger) are considered as potential occluders.
    OCCLUDER_MIN_DIAGONAL = target_radius * 0.3
    MAX_OCCLUDERS = 80

    def _is_excluded(path_str: str) -> bool:
        for ex in exclude_set:
            if path_str == ex or path_str.startswith(ex + "/"):
                return True
        return False

    containment_raw: List[Tuple[float, Gf.Range3d]] = []
    occluder_raw: List[Tuple[float, float, Gf.Range3d]] = []  # (dist, diag, box)

    for prim in stage.Traverse():
        if not prim.IsA(UsdGeom.Mesh):
            continue

        path_str = str(prim.GetPath())
        if _is_excluded(path_str):
            continue

        try:
            imageable = UsdGeom.Imageable(prim)
            vis = imageable.ComputeVisibility(Usd.TimeCode.Default())
            if vis == UsdGeom.Tokens.invisible:
                continue
        except Exception:
            pass

        try:
            world_bbox = bbox_cache.ComputeWorldBound(prim)
            rng = world_bbox.ComputeAlignedBox()
            if rng.IsEmpty():
                continue

            diag = (rng.GetMax() - rng.GetMin()).GetLength()
            if diag < MIN_BOX_DIAGONAL or diag > MAX_BOX_DIAGONAL:
                continue

            if target_centroid is not None:
                box_centre = (rng.GetMin() + rng.GetMax()) * 0.5
                dist = (box_centre - target_centroid).GetLength()
                if dist > MAX_DISTANCE:
                    continue
            else:
                dist = 0.0

            containment_raw.append((dist, rng))

            # Large boxes also go into the occluder list
            if diag >= OCCLUDER_MIN_DIAGONAL:
                occluder_raw.append((dist, diag, rng))
        except Exception:
            pass

    containment_raw.sort(key=lambda x: x[0])
    containment_raw = containment_raw[:MAX_PRIMS]
    containment_boxes = [rng for _, rng in containment_raw]

    # Sort occluders by size (largest first), then cap
    occluder_raw.sort(key=lambda x: -x[1])
    occluder_raw = occluder_raw[:MAX_OCCLUDERS]
    occluder_boxes = [rng for _, _, rng in occluder_raw]

    print(
        f"[camera_bbox] target_radius={target_radius:.1f}  "
        f"containment={len(containment_boxes)}  occluders={len(occluder_boxes)}  "
        f"occluder_min_diag={OCCLUDER_MIN_DIAGONAL:.1f}"
    )
    return containment_boxes, occluder_boxes


def _point_inside_box(pt: Gf.Vec3d, box: Gf.Range3d, margin: float = 0.0) -> bool:
    mn = box.GetMin()
    mx = box.GetMax()
    return (
        mn[0] - margin <= pt[0] <= mx[0] + margin and
        mn[1] - margin <= pt[1] <= mx[1] + margin and
        mn[2] - margin <= pt[2] <= mx[2] + margin
    )


def _segment_intersects_box(a: Gf.Vec3d, b: Gf.Vec3d, box: Gf.Range3d) -> bool:
    """
    Slab-method ray-AABB intersection test for segment a→b.
    Returns True if the segment passes through the box.
    """
    mn = box.GetMin()
    mx = box.GetMax()
    d = b - a
    t_min, t_max = 0.0, 1.0

    for i in range(3):
        di = d[i]
        ai = a[i]
        if abs(di) < 1e-12:
            if ai < mn[i] or ai > mx[i]:
                return False
        else:
            t1 = (mn[i] - ai) / di
            t2 = (mx[i] - ai) / di
            if t1 > t2:
                t1, t2 = t2, t1
            t_min = max(t_min, t1)
            t_max = min(t_max, t2)
            if t_min > t_max:
                return False

    return True


# ---------------------------------------------------------------------------
# Candidate generation and deterministic shape-aware scoring
# ---------------------------------------------------------------------------
#
# Strategy: always pick the same "best default" view for a given object based
# on its bounding box shape, then use the current camera direction only as a
# small tiebreaker between candidates that already score similarly.
#
# The key idea: look at the object's widest visible face.  If a magnet is
# elongated along X, the camera should look from the Y or Z direction so it
# sees the long side, not the end.  This is computed as the projected visible
# area of the bbox from each candidate direction.
#
# A lightweight occlusion check is also performed: the ray from the camera to
# the target centroid is tested against a small set of the LARGEST nearby
# meshes only.  This avoids the problem of the old approach (thousands of
# small AABBs giving false positives) while still penalizing positions that
# have a large structure directly in the way.
#
# Scoring (highest weight first):
#   1. Visible area   — how much of the bbox does this viewing direction expose
#   2. Elevation      — above looking down is preferred in industrial scenes
#   3. Occlusion      — penalty if a large object blocks the centroid ray
#   4. Distance       — slight preference for closer (tighter framing)
#   5. Direction cont — very small tiebreaker only
#   6. Containment    — hard reject if inside a mesh AABB
# ---------------------------------------------------------------------------

# Horizontal angles: 12 evenly spaced (every 30°)
_NUM_ANGLES = 12

# Elevation tiers as (label, elevation_angle_deg)
_ELEVATION_TIERS = [
    ("top",         90.0),
    ("high",        60.0),
    ("above",       35.0),
    ("level",        0.0),
    ("below",      -25.0),
    ("bottom",     -90.0),
]

# Distance multipliers — tighter than before
_DISTANCE_TIERS = [
    ("tight",    1.2),
    ("context",  1.8),
    ("far",      2.5),
]

# Score weights
_W_VISIBLE_AREA = 50.0   # how much of the object this angle shows
_W_ELEVATION    = 20.0   # above is better
_W_OCCLUSION    = -15.0  # penalty per large occluder blocking the centroid ray
_W_DISTANCE     =  5.0   # prefer closer framing
_W_DIRECTION    =  3.0   # tiny tiebreaker for current camera direction
# Containment margin — how far outside a mesh AABB the camera must be (in
# scene units).  Larger values are safer in dense scenes but may reject
# more candidates.
_CONTAINMENT_MARGIN = 5.0


def _compute_visible_area(
    view_dir: Gf.Vec3d,
    extents: Gf.Vec3d,
) -> float:
    """
    Compute the projected area of the bounding box as seen from `view_dir`.

    For an axis-aligned box with extents (ex, ey, ez), the projected area
    from a viewing direction (dx, dy, dz) is:

        area = ex*ey*|dz| + ex*ez*|dy| + ey*ez*|dx|

    This is the sum of the three face-pair areas, each weighted by how much
    that face pair is turned toward the camera.  It gives the exact silhouette
    area of an AABB.

    The result is normalized by dividing by the maximum possible projected
    area (which occurs when you look at the largest face straight-on) so the
    score is in [0, 1].
    """
    ex = abs(float(extents[0]))
    ey = abs(float(extents[1]))
    ez = abs(float(extents[2]))

    dx = abs(float(view_dir[0]))
    dy = abs(float(view_dir[1]))
    dz = abs(float(view_dir[2]))

    area = ex * ey * dz + ex * ez * dy + ey * ez * dx

    # Normalize: maximum projected area is the area of the largest face
    face_areas = [ex * ey, ex * ez, ey * ez]
    max_face = max(face_areas) if face_areas else 1.0
    if max_face < 1e-12:
        return 0.0

    return area / max_face


def _generate_candidates(
    centroid: Gf.Vec3d,
    extents: Gf.Vec3d,
    radius: float,
) -> List[Tuple[str, Gf.Vec3d, dict]]:
    """
    Generate candidate camera positions covering the full sphere around the
    target at multiple elevations and distances.

    Returns list of (label, position, metadata_dict) tuples.
    """
    cx = float(centroid[0])
    cy = float(centroid[1])
    cz = float(centroid[2])

    candidates: List[Tuple[str, Gf.Vec3d, dict]] = []

    for dist_label, dist_mult in _DISTANCE_TIERS:
        dist = radius * dist_mult

        for elev_label, elev_deg in _ELEVATION_TIERS:
            elev_rad = math.radians(elev_deg)
            cos_elev = math.cos(elev_rad)
            sin_elev = math.sin(elev_rad)

            # For top/bottom, one position only (no horizontal variation)
            if abs(elev_deg) >= 89.0:
                dz = dist * sin_elev
                pos = Gf.Vec3d(cx, cy, cz + dz)
                label = f"{dist_label}_{elev_label}"
                candidates.append((label, pos, {
                    "elevation_label": elev_label,
                    "distance_label": dist_label,
                    "elevation_deg": elev_deg,
                }))
                continue

            # Horizontal ring at this elevation
            horiz_dist = dist * cos_elev
            dz = dist * sin_elev

            for angle_idx in range(_NUM_ANGLES):
                angle_rad = (2.0 * math.pi * angle_idx) / _NUM_ANGLES
                dx = math.cos(angle_rad) * horiz_dist
                dy = math.sin(angle_rad) * horiz_dist
                pos = Gf.Vec3d(cx + dx, cy + dy, cz + dz)
                label = f"{dist_label}_a{angle_idx}_{elev_label}"
                candidates.append((label, pos, {
                    "elevation_label": elev_label,
                    "distance_label": dist_label,
                    "elevation_deg": elev_deg,
                }))

    print(f"[camera_candidates] generated {len(candidates)} candidates")
    return candidates


def _score_candidate(
    pos: Gf.Vec3d,
    centroid: Gf.Vec3d,
    extents: Gf.Vec3d,
    meta: dict,
    containment_boxes: List[Gf.Range3d],
    occluder_boxes: List[Gf.Range3d],
    current_cam_dir: Optional[Gf.Vec3d],
) -> float:
    """
    Score a candidate camera position.  Higher = better.
    Returns -inf if the position is inside a mesh AABB.

    This scoring is deterministic for a given object: the same object always
    gets the same best candidate (unless containment rejection removes it).
    The current camera direction is only a very small tiebreaker.

    Components:
      1. Containment:   hard reject if inside geometry (with margin)
      2. Visible area:  projected bbox silhouette area from this direction
      3. Elevation:     above-and-to-the-side is preferred
      4. Occlusion:     penalty per large object blocking the centroid ray
      5. Distance:      prefer closer framing
      6. Direction:     tiny tiebreaker toward current camera direction
    """
    # 1. Containment: hard reject (with margin)
    for box in containment_boxes:
        if _point_inside_box(pos, box, margin=_CONTAINMENT_MARGIN):
            return float("-inf")

    score = 0.0

    # 2. Visible area — the dominant factor
    view_dir = _normalize_vec3(centroid - pos)
    visible_area = _compute_visible_area(view_dir, extents)
    score += _W_VISIBLE_AREA * visible_area

    # 3. Elevation preference
    elev = meta.get("elevation_deg", 0.0)
    if 25.0 <= elev <= 65.0:
        score += _W_ELEVATION * 1.0
    elif elev >= 80.0:
        score += _W_ELEVATION * 0.75
    elif -10.0 <= elev < 25.0:
        score += _W_ELEVATION * 0.4
    elif elev < -10.0:
        score += _W_ELEVATION * 0.1

    # 4. Occlusion — check if large nearby objects block the centroid ray
    #    Only tested against the small set of largest meshes, not thousands.
    for box in occluder_boxes:
        if _segment_intersects_box(pos, centroid, box):
            score += _W_OCCLUSION

    # 5. Distance preference — prefer closer (tighter framing)
    dist_label = meta.get("distance_label", "tight")
    if dist_label == "tight":
        score += _W_DISTANCE * 1.0
    elif dist_label == "context":
        score += _W_DISTANCE * 0.5
    else:
        score += _W_DISTANCE * 0.2

    # 6. Direction continuity — tiny tiebreaker only
    if current_cam_dir is not None:
        dot = (
            float(view_dir[0]) * float(current_cam_dir[0]) +
            float(view_dir[1]) * float(current_cam_dir[1]) +
            float(view_dir[2]) * float(current_cam_dir[2])
        )
        direction_score = (dot + 1.0) * 0.5  # remap [-1,1] → [0,1]
        score += _W_DIRECTION * direction_score

    return score


def _pick_best_camera_position(
    centroid: Gf.Vec3d,
    extents: Gf.Vec3d,
    radius: float,
    containment_boxes: List[Gf.Range3d],
    occlusion_boxes: List[Gf.Range3d],
    current_cam_pos: Optional[Gf.Vec3d] = None,
) -> Optional[Gf.Vec3d]:
    """
    Pick the best camera position using heuristic scoring only (no GPU).

    This is the synchronous fallback used by _auto_frame and as a pre-filter
    for the GPU-based scoring in _pick_best_camera_position_gpu.
    """
    current_cam_dir: Optional[Gf.Vec3d] = None
    if current_cam_pos is not None:
        to_target = centroid - current_cam_pos
        if to_target.GetLength() > 1e-3:
            current_cam_dir = _normalize_vec3(to_target)

    candidates = _generate_candidates(centroid, extents, radius)

    best_pos = None
    best_score = float("-inf")
    best_label = ""

    for label, pos, meta in candidates:
        score = _score_candidate(
            pos, centroid, extents, meta,
            containment_boxes, occlusion_boxes, current_cam_dir,
        )

        if score > best_score:
            best_score = score
            best_pos = pos
            best_label = label

    if best_pos is None or best_score == float("-inf"):
        print("[camera_candidate] All candidates rejected by containment, using fallback.")
        best_pos = _compute_target_camera_pose_corner_above(
            centroid, extents,
            extra_x=500.0, extra_y=500.0, extra_z=350.0,
        )
        best_label = "fallback_corner_above"

    print(
        f"[camera_candidate] Selected: {best_label}  "
        f"pos=({best_pos[0]:.1f}, {best_pos[1]:.1f}, {best_pos[2]:.1f})  "
        f"score={best_score:.1f}"
    )
    return best_pos


def _pick_top_candidates(
    centroid: Gf.Vec3d,
    extents: Gf.Vec3d,
    radius: float,
    containment_boxes: List[Gf.Range3d],
    occlusion_boxes: List[Gf.Range3d],
    current_cam_pos: Optional[Gf.Vec3d] = None,
    top_n: int = 6,
) -> List[Tuple[str, Gf.Vec3d, float]]:
    """
    Return the top N candidate positions by heuristic score.
    Used as a pre-filter before GPU-based visibility scoring.

    Returns list of (label, position, heuristic_score) sorted best-first.
    """
    current_cam_dir: Optional[Gf.Vec3d] = None
    if current_cam_pos is not None:
        to_target = centroid - current_cam_pos
        if to_target.GetLength() > 1e-3:
            current_cam_dir = _normalize_vec3(to_target)

    candidates = _generate_candidates(centroid, extents, radius)

    scored: List[Tuple[str, Gf.Vec3d, float]] = []
    for label, pos, meta in candidates:
        score = _score_candidate(
            pos, centroid, extents, meta,
            containment_boxes, occlusion_boxes, current_cam_dir,
        )
        if score > float("-inf"):
            scored.append((label, pos, score))

    scored.sort(key=lambda x: -x[2])

    if not scored:
        fallback = _compute_target_camera_pose_corner_above(
            centroid, extents,
            extra_x=500.0, extra_y=500.0, extra_z=350.0,
        )
        scored = [("fallback_corner_above", fallback, 0.0)]

    top = scored[:top_n]
    print(f"[camera_top_candidates] returning {len(top)} of {len(scored)} viable candidates")
    for label, pos, score in top:
        print(f"  {label:30s}  score={score:.1f}")
    return top


def _pick_diverse_candidates(
    centroid: Gf.Vec3d,
    extents: Gf.Vec3d,
    radius: float,
    containment_boxes: List[Gf.Range3d],
    occlusion_boxes: List[Gf.Range3d],
    current_cam_pos: Optional[Gf.Vec3d] = None,
) -> List[Tuple[str, Gf.Vec3d, float]]:
    """
    Pick candidates that guarantee maximum directional diversity for GPU
    testing.  Instead of taking the top N by heuristic (which may all be
    similar angles), select the best candidate from each distinct viewing
    direction:

      - top-down
      - 4 cardinal directions at high elevation (NE, NW, SE, SW at 35°)
      - 4 cardinal directions at level (N, E, S, W at 0°)
      - best heuristic overall (in case it found something good)

    Each "slot" picks the highest-heuristic candidate in its angular
    neighbourhood.  This guarantees that the GPU scoring always evaluates
    at least one position from every major direction.

    Returns list of (label, position, heuristic_score).
    """
    current_cam_dir: Optional[Gf.Vec3d] = None
    if current_cam_pos is not None:
        to_target = centroid - current_cam_pos
        if to_target.GetLength() > 1e-3:
            current_cam_dir = _normalize_vec3(to_target)

    candidates = _generate_candidates(centroid, extents, radius)

    # Score all candidates and attach their metadata
    scored_with_meta: List[Tuple[str, Gf.Vec3d, float, dict]] = []
    for label, pos, meta in candidates:
        score = _score_candidate(
            pos, centroid, extents, meta,
            containment_boxes, occlusion_boxes, current_cam_dir,
        )
        if score > float("-inf"):
            scored_with_meta.append((label, pos, score, meta))

    if not scored_with_meta:
        fallback = _compute_target_camera_pose_corner_above(
            centroid, extents,
            extra_x=500.0, extra_y=500.0, extra_z=350.0,
        )
        return [("fallback_corner_above", fallback, 0.0)]

    # Sort by score for the "best overall" slot
    scored_with_meta.sort(key=lambda x: -x[2])

    # Define directional slots.
    # Each slot is (slot_name, elevation_range, angle_range_degrees)
    # angle_range is (min_deg, max_deg) in the XY plane, None = any angle
    _DIRECTION_SLOTS = [
        # Top-down: any horizontal angle, elevation >= 80°
        ("top_down",    (80.0, 91.0),   None),
        # High elevation, 4 quadrants
        ("high_NE",     (25.0, 70.0),   (0.0, 90.0)),
        ("high_NW",     (25.0, 70.0),   (90.0, 180.0)),
        ("high_SW",     (25.0, 70.0),   (180.0, 270.0)),
        ("high_SE",     (25.0, 70.0),   (270.0, 360.0)),
        # Level, 4 cardinal directions
        ("level_E",     (-15.0, 25.0),  (315.0, 405.0)),   # wraps around 0°
        ("level_N",     (-15.0, 25.0),  (45.0, 135.0)),
        ("level_W",     (-15.0, 25.0),  (135.0, 225.0)),
        ("level_S",     (-15.0, 25.0),  (225.0, 315.0)),
        # Bottom-up
        ("bottom_up",   (-91.0, -25.0), None),
    ]

    def _candidate_angle_deg(pos: Gf.Vec3d) -> float:
        """Horizontal angle from centroid to candidate in degrees [0, 360)."""
        dx = float(pos[0]) - float(centroid[0])
        dy = float(pos[1]) - float(centroid[1])
        angle = math.degrees(math.atan2(dy, dx))
        if angle < 0:
            angle += 360.0
        return angle

    def _candidate_elevation_deg(pos: Gf.Vec3d) -> float:
        """Elevation angle from centroid to candidate."""
        dx = float(pos[0]) - float(centroid[0])
        dy = float(pos[1]) - float(centroid[1])
        dz = float(pos[2]) - float(centroid[2])
        horiz = math.hypot(dx, dy)
        if horiz < 1e-6:
            return 90.0 if dz > 0 else -90.0
        return math.degrees(math.atan2(dz, horiz))

    def _in_angle_range(angle_deg: float, rng) -> bool:
        if rng is None:
            return True
        lo, hi = rng
        # Handle wrap-around (e.g. 315° to 405° means 315° to 45°)
        if hi > 360.0:
            return angle_deg >= lo or angle_deg <= (hi - 360.0)
        return lo <= angle_deg <= hi

    # Pick the best candidate for each slot
    selected: dict[str, Tuple[str, Gf.Vec3d, float]] = {}
    selected_positions: set = set()

    for slot_name, elev_range, angle_range in _DIRECTION_SLOTS:
        elev_lo, elev_hi = elev_range
        best_in_slot = None
        best_score_in_slot = float("-inf")

        for label, pos, score, meta in scored_with_meta:
            elev = _candidate_elevation_deg(pos)
            if not (elev_lo <= elev <= elev_hi):
                continue

            angle = _candidate_angle_deg(pos)
            if not _in_angle_range(angle, angle_range):
                continue

            if score > best_score_in_slot:
                best_score_in_slot = score
                best_in_slot = (label, pos, score)

        if best_in_slot is not None:
            # Avoid exact duplicates
            pos_key = (round(best_in_slot[1][0], 1), round(best_in_slot[1][1], 1), round(best_in_slot[1][2], 1))
            if pos_key not in selected_positions:
                selected[slot_name] = best_in_slot
                selected_positions.add(pos_key)

    # Always include the overall best heuristic candidate
    best_overall = scored_with_meta[0]
    pos_key = (round(best_overall[1][0], 1), round(best_overall[1][1], 1), round(best_overall[1][2], 1))
    if pos_key not in selected_positions:
        selected["best_heuristic"] = (best_overall[0], best_overall[1], best_overall[2])

    result = list(selected.values())
    print(f"[camera_diverse] selected {len(result)} diverse candidates from {len(scored_with_meta)} viable:")
    for slot_name, entry in selected.items():
        print(f"  {slot_name:16s} → {entry[0]:30s}  score={entry[2]:.1f}")

    return result


# ---------------------------------------------------------------------------
# GPU-based visibility scoring using instance segmentation
# ---------------------------------------------------------------------------
#
# For each candidate position, render a frame from a HIDDEN offscreen
# viewport and count how many unique instance IDs are visible in the center
# of the frame.  More unique IDs = the camera can see more distinct objects
# in the target area = better view (not blocked by a single large surface).
#
# When inside a concrete block: ~2 unique IDs (the block + background).
# When looking at a complex object unoccluded: ~50-100+ unique IDs.
#
# The offscreen viewport, its camera, and the instance segmentation sensor
# are created lazily on first use and kept alive for the session lifetime.
# This avoids flickering (the main camera never moves during scoring) and
# avoids crashes from repeated sensor enable/disable cycles.
# ---------------------------------------------------------------------------

_GPU_SCORING_ENABLED = True
_GPU_SETTLE_FRAMES = 2     # frames to wait after moving offscreen camera
_GPU_TOP_N = 6             # how many heuristic candidates to test with GPU

# Persistent offscreen viewport state
_offscreen_state = {
    "ready": False,
    "window": None,
    "vp_widget": None,
    "vp_api": None,
    "camera_path": None,
    "sd_sensors": None,
    "SensorType": None,
}

_OFFSCREEN_CAMERA_PATH = "/World/_CERN_GPU_ScoringCamera"
_OFFSCREEN_RESOLUTION = (320, 240)


async def _ensure_offscreen_viewport():
    """
    Create the hidden offscreen viewport, its dedicated camera, and enable
    instance segmentation on it.  Called once on first use; everything stays
    alive permanently.

    Returns True if the offscreen viewport is ready.
    """
    state = _offscreen_state

    if state["ready"]:
        return True

    try:
        from omni.syntheticdata import sensors as sd_sensors
        from omni.syntheticdata._syntheticdata import SensorType
        from omni.kit.widget.viewport import ViewportWidget
        import omni.ui as ui
    except ImportError:
        print("[gpu_score] required modules not available")
        return False

    state["sd_sensors"] = sd_sensors
    state["SensorType"] = SensorType

    try:
        # Create a dedicated camera for scoring
        stage = omni.usd.get_context().get_stage()
        if stage is None:
            return False

        cam_path = _OFFSCREEN_CAMERA_PATH
        cam_prim = stage.GetPrimAtPath(cam_path)
        if not cam_prim or not cam_prim.IsValid():
            cam = UsdGeom.Camera.Define(stage, cam_path)
            cam_prim = cam.GetPrim()
            xform = UsdGeom.Xformable(cam_prim)
            xform.ClearXformOpOrder()
            t_op = xform.AddTranslateOp()
            r_op = xform.AddRotateXYZOp()
            t_op.Set(Gf.Vec3d(0.0, 0.0, 0.0))
            r_op.Set(Gf.Vec3f(0.0, 0.0, 0.0))

        state["camera_path"] = cam_path

        # Create hidden window with offscreen viewport
        window = ui.Window(
            "_cern_gpu_scoring",
            width=1,
            height=1,
            visible=False,
            flags=ui.WINDOW_FLAGS_NO_TITLE_BAR | ui.WINDOW_FLAGS_NO_RESIZE,
        )
        with window.frame:
            vp_widget = ViewportWidget(
                usd_context_name="",
                resolution=_OFFSCREEN_RESOLUTION,
            )

        vp_api = vp_widget.viewport_api
        state["window"] = window
        state["vp_widget"] = vp_widget
        state["vp_api"] = vp_api

        # Point offscreen viewport at our dedicated camera
        vp_api.camera_path = cam_path

        # Let the viewport initialize
        for _ in range(30):
            await omni.kit.app.get_app().next_update_async()

        # Enable instance segmentation on the offscreen viewport
        sd_sensors.enable_sensors(vp_api, [SensorType.InstanceSegmentation])
        for _ in range(20):
            await omni.kit.app.get_app().next_update_async()

        # Verify it works
        import numpy as np
        test_seg = sd_sensors.get_instance_segmentation(vp_api, parsed=False, return_mapping=False)
        if test_seg is None or test_seg.size == 0:
            print("[gpu_score] offscreen viewport produced empty segmentation")
            return False

        state["ready"] = True
        print(
            f"[gpu_score] Offscreen viewport ready: "
            f"resolution={_OFFSCREEN_RESOLUTION}, "
            f"camera={cam_path}, "
            f"test_seg={test_seg.shape}"
        )
        return True

    except Exception as e:
        import traceback
        print(f"[gpu_score] offscreen viewport setup failed: {e}")
        traceback.print_exc()
        return False


async def _gpu_score_candidate(
    stage,
    candidate_pos: Gf.Vec3d,
    look_at: Gf.Vec3d,
) -> int:
    """
    Move the offscreen camera to candidate_pos, wait for render, return
    the number of unique instance IDs in the center 25% of the frame.

    The main viewport camera is never touched.
    """
    import numpy as np

    state = _offscreen_state
    if not state["ready"]:
        return 0

    cam_path = state["camera_path"]
    vp_api = state["vp_api"]
    sd_sensors = state["sd_sensors"]

    cam_prim = stage.GetPrimAtPath(cam_path)
    if not cam_prim or not cam_prim.IsValid():
        return 0

    xf = UsdGeom.Xformable(cam_prim)
    ops_map = {op.GetOpName(): op for op in xf.GetOrderedXformOps()}
    translate_op = ops_map.get("xformOp:translate")
    rotate_op = ops_map.get("xformOp:rotateXYZ")

    if translate_op is None:
        return 0

    # Compute the rotation to face the target
    target_rot = None
    if rotate_op is not None:
        target_rot = _compute_look_at_rotateXYZ(
            stage, cam_prim, translate_op, rotate_op,
            candidate_pos, look_at,
        )

    # Move the offscreen camera (main camera untouched)
    session_layer = stage.GetSessionLayer()
    with Usd.EditContext(stage, session_layer):
        translate_op.Set(candidate_pos)
        if rotate_op is not None and target_rot is not None:
            rotate_op.Set(target_rot)

    # Wait for the offscreen viewport to render
    for _ in range(_GPU_SETTLE_FRAMES):
        await omni.kit.app.get_app().next_update_async()

    # Grab instance segmentation from the offscreen viewport
    try:
        seg = sd_sensors.get_instance_segmentation(vp_api, parsed=False, return_mapping=False)
    except Exception as e:
        print(f"[gpu_score] segmentation failed: {e}")
        return 0

    if seg is None or seg.size == 0:
        return 0

    h, w = seg.shape

    # Count unique IDs in center 25% of frame
    y1, y2 = 3 * h // 8, 5 * h // 8
    x1, x2 = 3 * w // 8, 5 * w // 8
    center = seg[y1:y2, x1:x2]
    unique_count = len(np.unique(center))

    return unique_count


async def _pick_best_camera_position_gpu(
    stage,
    camera_path: str,
    centroid: Gf.Vec3d,
    extents: Gf.Vec3d,
    radius: float,
    containment_boxes: List[Gf.Range3d],
    occlusion_boxes: List[Gf.Range3d],
    current_cam_pos: Optional[Gf.Vec3d] = None,
) -> Optional[Gf.Vec3d]:
    """
    GPU-accelerated camera position selection using a hidden offscreen viewport.

    Strategy: the heuristic determines PREFERENCE ORDER (3/4 engineering view
    first), and the GPU acts as a VETO — rejecting positions where the view
    is blocked.

    1. Pick diverse candidates from all major directions.
    2. Sort them by heuristic score (preferred view first).
    3. GPU test them in preference order.
    4. Accept the FIRST candidate that passes the minimum visibility threshold.

    This means the 3/4 engineering view wins whenever it's not blocked.
    We only fall to other angles (top-down, side, etc.) when the preferred
    views are actually occluded.

    The main viewport camera is never moved during scoring — no flickering.

    Falls back to the heuristic-only pick if GPU scoring fails.
    """
    # Get diverse candidates covering all directions
    diverse = _pick_diverse_candidates(
        centroid, extents, radius,
        containment_boxes, occlusion_boxes,
        current_cam_pos,
    )

    if not diverse:
        return _pick_best_camera_position(
            centroid, extents, radius,
            containment_boxes, occlusion_boxes, current_cam_pos,
        )

    # Sort by heuristic score descending — preferred views first
    diverse.sort(key=lambda x: -x[2])

    # Ensure offscreen viewport is ready (lazy init, persistent)
    offscreen_ok = await _ensure_offscreen_viewport()
    if not offscreen_ok:
        print("[gpu_score] offscreen viewport not available, falling back to heuristic")
        return diverse[0][1]

    # Minimum unique IDs to accept a position as "not blocked".
    # From testing: inside concrete = ~2, clear view = ~50-100+.
    # Threshold of 8 means "I can see several distinct objects, not just
    # a wall".
    GPU_ACCEPT_THRESHOLD = 8

    try:
        # Test candidates in preference order, accept first good one
        all_scores: List[Tuple[str, Gf.Vec3d, float, int]] = []

        for label, pos, heuristic_score in diverse:
            gpu_score = await _gpu_score_candidate(stage, pos, centroid)
            all_scores.append((label, pos, heuristic_score, gpu_score))
            print(
                f"[gpu_score] {label:30s}  "
                f"heuristic={heuristic_score:.1f}  "
                f"gpu_unique_ids={gpu_score}  "
                f"{'ACCEPT' if gpu_score >= GPU_ACCEPT_THRESHOLD else 'reject'}"
            )

            # Accept the first candidate that passes the threshold
            if gpu_score >= GPU_ACCEPT_THRESHOLD:
                print(
                    f"[gpu_score] Accepted (first above threshold): {label}  "
                    f"pos=({pos[0]:.1f}, {pos[1]:.1f}, {pos[2]:.1f})"
                )
                return pos

        # None passed the threshold — pick the one with the most unique IDs
        # as a last resort (least bad option)
        all_scores.sort(key=lambda x: -x[3])
        best = all_scores[0]
        print(
            f"[gpu_score] No candidate passed threshold ({GPU_ACCEPT_THRESHOLD}). "
            f"Using least-bad: {best[0]}  gpu_unique_ids={best[3]}  "
            f"pos=({best[1][0]:.1f}, {best[1][1]:.1f}, {best[1][2]:.1f})"
        )
        return best[1]

    except Exception as e:
        import traceback
        print(f"[gpu_score] failed, falling back to heuristic: {e}")
        traceback.print_exc()
        return diverse[0][1]



# ---------------------------------------------------------------------------
# Legacy camera target helpers (kept for _auto_frame / undo flows)
# ---------------------------------------------------------------------------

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
    right   = Gf.Vec3d(world[0][0], world[0][1], world[0][2]).GetNormalized()
    up      = Gf.Vec3d(world[1][0], world[1][1], world[1][2]).GetNormalized()
    forward = Gf.Vec3d(-world[2][0], -world[2][1], -world[2][2]).GetNormalized()

    to_center    = centroid - cam_pos
    offset_right   = to_center * right
    offset_up      = to_center * up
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
            focal    = float(cam.GetFocalLengthAttr().Get() or 50.0)
            horiz_ap = float(cam.GetHorizontalApertureAttr().Get() or 20.955)
            horiz_fov_deg = math.degrees(2.0 * math.atan((horiz_ap * 0.5) / focal))
    except Exception:
        pass

    horiz_fov   = math.radians(max(1.0, horiz_fov_deg))
    vert_fov    = 2.0 * math.atan(math.tan(horiz_fov * 0.5) / max(aspect, 1e-6))
    limiting_fov = min(horiz_fov, vert_fov)
    fit_distance = (radius * 1.10) / max(math.tan(limiting_fov * 0.5), 1e-6)

    target_pos = (
        cam_pos
        + right   * offset_right
        + up      * offset_up
        + forward * (offset_forward - fit_distance)
    )
    return target_pos


# ---------------------------------------------------------------------------
# Interpolation / angle helpers
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# Camera pose capture / restore / animation
# ---------------------------------------------------------------------------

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
            rotate_op    = ops_list.get("xformOp:rotateXYZ")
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


async def _animate_camera_to(
    stage,
    camera_path: str,
    target_pos: Gf.Vec3d,
    look_at: Optional[Gf.Vec3d] = None,
    frames: int = 40,
):
    """
    Smoothly move the camera to target_pos and rotate it to face look_at.

    Rotation is derived by building a proper look-at matrix, then reading the
    resulting world transform back from the stage and decomposing it into the
    XYZ Euler angles the camera xformOp:rotateXYZ expects.
    This avoids all manual Euler convention guessing.
    """
    cam_prim = stage.GetPrimAtPath(camera_path)
    if not cam_prim or not cam_prim.IsValid():
        print(f"[_animate_camera_to] invalid camera prim: {camera_path}")
        return

    xf = UsdGeom.Xformable(cam_prim)
    ops_list     = {op.GetOpName(): op for op in xf.GetOrderedXformOps()}
    translate_op = ops_list.get("xformOp:translate")
    rotate_op    = ops_list.get("xformOp:rotateXYZ")

    if translate_op is None:
        print(f"[_animate_camera_to] missing xformOp:translate on {camera_path}")
        return

    start_pos = Gf.Vec3d(translate_op.Get())
    start_rot = Gf.Vec3f(rotate_op.Get()) if rotate_op else None

    # Compute the target rotation by temporarily placing the camera at target_pos,
    # then reading back the world transform to decompose into XYZ Euler angles.
    target_rot: Optional[Gf.Vec3f] = None
    if look_at is not None and rotate_op is not None and start_rot is not None:
        target_rot = _compute_look_at_rotateXYZ(stage, cam_prim, translate_op, rotate_op, target_pos, look_at)

    print(f"[_animate_camera_to] camera={camera_path}")
    print(f"[_animate_camera_to] start_pos={start_pos}  target_pos={target_pos}")
    print(f"[_animate_camera_to] start_rot={start_rot}  target_rot={target_rot}")

    session_layer = stage.GetSessionLayer()

    for i in range(1, frames + 1):
        t = _smooth_step(i / frames)
        new_pos = _lerp_vec3(start_pos, target_pos, t)
        with Usd.EditContext(stage, session_layer):
            translate_op.Set(new_pos)
            if target_rot is not None and start_rot is not None and rotate_op is not None:
                rotate_op.Set(_lerp_angles(start_rot, target_rot, t))
        await omni.kit.app.get_app().next_update_async()


def _compute_look_at_rotateXYZ(
    stage,
    cam_prim,
    translate_op,
    rotate_op,
    cam_pos: Gf.Vec3d,
    look_at: Gf.Vec3d,
) -> Optional[Gf.Vec3f]:
    """
    Find the rotateXYZ values that make the camera at cam_pos face look_at.

    Strategy:
      1. Build the desired world-space look-at matrix using GfMatrix4d.SetLookAt.
      2. Strip the parent transform so we get the local rotation.
      3. Call GfMatrix4d.DecomposeRotation(X, Y, Z) to extract XYZ Euler angles.
         This is an instance method on GfMatrix4d that returns a GfVec3d of degrees.
    """
    orig_translate = translate_op.Get()
    orig_rotate    = rotate_op.Get()
    session_layer  = stage.GetSessionLayer()

    try:
        # Temporarily zero the rotation and place camera at cam_pos so we can
        # read the parent-to-world transform cleanly.
        with Usd.EditContext(stage, session_layer):
            translate_op.Set(cam_pos)
            rotate_op.Set(Gf.Vec3f(0.0, 0.0, 0.0))

        xf = UsdGeom.Xformable(cam_prim)
        world_xform = xf.ComputeLocalToWorldTransform(Usd.TimeCode.Default())

        # Parent transform = world transform with our local translate removed.
        parent_xform = Gf.Matrix4d(world_xform)
        parent_xform.SetTranslateOnly(Gf.Vec3d(0, 0, 0))
        # Actually we need: parent = world * inv(local_translate)
        # With rotate=0, local_translate just moves by cam_pos.
        # So parent = world without the translation column effect.
        # Simpler: compute parent as world_xform * translate_back
        t_back = Gf.Matrix4d(1.0)
        t_back.SetTranslateOnly(-cam_pos)
        parent_xform = world_xform * t_back
        parent_xform.SetTranslateOnly(Gf.Vec3d(0, 0, 0))

        # Build the desired world-space look-at matrix.
        # GfMatrix4d.SetLookAt(eye, center, up) sets up a camera transform
        # where the camera is at eye, looking toward center, with up as world up.
        world_up = Gf.Vec3d(0.0, 0.0, 1.0)
        fwd = look_at - cam_pos
        if abs(Gf.Dot(fwd.GetNormalized(), world_up)) > 0.999:
            world_up = Gf.Vec3d(0.0, 1.0, 0.0)

        look_at_mat = Gf.Matrix4d(1.0)
        look_at_mat.SetLookAt(cam_pos, look_at, world_up)

        # SetLookAt produces a view matrix (world-to-camera), so invert to get
        # the camera-to-world (object) matrix, which is what xformOp uses.
        cam_world_mat = look_at_mat.GetInverse()

        # Convert to local space by removing parent transform.
        parent_inv = parent_xform.GetInverse()
        local_mat = cam_world_mat * parent_inv
        local_mat.SetTranslateOnly(Gf.Vec3d(0, 0, 0))

        # Decompose local rotation into XYZ Euler angles.
        # Confirmed working pattern from NVIDIA developer forums:
        # reversed(Gf.Matrix3d()) yields the identity rows in reverse (Z,Y,X axes).
        # Decompose() returns angles around each of those axes, then we reverse
        # the result to get (X, Y, Z) order.
        local_mat.Orthonormalize()
        angles = local_mat.ExtractRotation().Decompose(*reversed(Gf.Matrix3d()))
        result = Gf.Vec3f(*reversed(angles))  # Z,Y,X → X,Y,Z
        print(f"[look_at_matrix] euler_xyz=({result[0]:.2f}, {result[1]:.2f}, {result[2]:.2f})")
        return result

    except Exception as e:
        print(f"[_compute_look_at_rotateXYZ] failed: {e}")
        return None

    finally:
        with Usd.EditContext(stage, session_layer):
            translate_op.Set(orig_translate)
            rotate_op.Set(orig_rotate)