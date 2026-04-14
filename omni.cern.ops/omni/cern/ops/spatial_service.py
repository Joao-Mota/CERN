"""
Spatial query service for bounding volume and adjacency queries.

Provides two core capabilities:
  1. Spatial Envelope — find objects whose bounding box intersects a region
  2. Adjacency — find objects whose bounding box is within a tolerance
     distance of a reference object's bounding box

All queries operate on the USD stage using UsdGeom.BBoxCache for
bounding box computation.  Results are returned as lists of prim paths
with optional metadata.
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Tuple

import omni.usd
from pxr import Gf, Usd, UsdGeom


_PLM_ATTRS = (
    "cern:plm:item_number",
    "cern:plm:id",
    "cern:plm:keyed_name",
    "cern:plm:classification",
)


# ---------------------------------------------------------------------------
# BBox cache helper
# ---------------------------------------------------------------------------

def _get_bbox_cache() -> UsdGeom.BBoxCache:
    return UsdGeom.BBoxCache(
        Usd.TimeCode.Default(),
        includedPurposes=[UsdGeom.Tokens.default_, UsdGeom.Tokens.render, UsdGeom.Tokens.proxy],
        useExtentsHint=True,
    )


def _compute_world_aabb(prim, bbox_cache: UsdGeom.BBoxCache) -> Optional[Gf.Range3d]:
    """Compute axis-aligned bounding box in world space for a prim."""
    try:
        world_bbox = bbox_cache.ComputeWorldBound(prim)
        rng = world_bbox.ComputeAlignedBox()
        if rng.IsEmpty():
            return None
        return rng
    except Exception:
        return None


def _get_attr_str(prim, name: str) -> Optional[str]:
    """Read a prim attribute as a trimmed string."""
    try:
        attr = prim.GetAttribute(name)
        if not attr or not attr.IsValid():
            return None
        value = attr.Get()
        if value is None:
            return None
        text = str(value).strip()
        return text or None
    except Exception:
        return None


def _has_plm_info(prim) -> bool:
    """Whether a prim carries PLM metadata fields used by the catalog."""
    return any(_get_attr_str(prim, attr_name) for attr_name in _PLM_ATTRS)


def _find_parent_with_plm(prim):
    """Walk up from a prim to the first ancestor carrying PLM metadata."""
    current = prim
    while current and current.IsValid():
        if _has_plm_info(current):
            return current
        current = current.GetParent()
    return None


class OBB:
    """
    Oriented Bounding Box — tight bbox aligned to the object's local axes.

    Attributes:
        center: World-space center of the box
        axes:   3 unit vectors (columns of the rotation matrix)
        half:   Half-extents along each axis
    """
    __slots__ = ("center", "axes", "half")

    def __init__(self, center, axes, half):
        self.center = center   # Gf.Vec3d
        self.axes = axes       # list of 3 Gf.Vec3d (unit vectors)
        self.half = half       # list of 3 floats


def _compute_obb(prim, bbox_cache: UsdGeom.BBoxCache) -> Optional[OBB]:
    """
    Compute an Oriented Bounding Box from the prim's local bound + transform.

    Uses ComputeWorldBound which returns GfBBox3d containing:
      - GetRange(): local-space AABB (tight around geometry)
      - GetMatrix(): transform from local to world (includes rotation)
    """
    try:
        world_bbox = bbox_cache.ComputeWorldBound(prim)
        local_range = world_bbox.GetRange()
        if local_range.IsEmpty():
            return None

        matrix = world_bbox.GetMatrix()

        # Local-space center and half-extents
        local_min = local_range.GetMin()
        local_max = local_range.GetMax()
        local_center = (local_min + local_max) * 0.5
        local_half = (local_max - local_min) * 0.5

        # Transform center to world space
        world_center = matrix.Transform(local_center)

        # Extract rotation axes from the matrix columns, normalized.
        # Gf.Matrix4d uses [row][col] indexing.
        axes = []
        for col in range(3):
            axis = Gf.Vec3d(matrix[0][col], matrix[1][col], matrix[2][col])
            length = axis.GetLength()
            if length < 1e-10:
                return None
            axes.append(axis / length)

        # Scale the half-extents by the matrix scale
        half = []
        for col in range(3):
            axis = Gf.Vec3d(matrix[0][col], matrix[1][col], matrix[2][col])
            scale = axis.GetLength()
            half.append(abs(float(local_half[col])) * scale)

        return OBB(center=world_center, axes=axes, half=half)

    except Exception as e:
        return None


def _obb_intersects_obb(a: OBB, b: OBB) -> bool:
    """
    Separating Axis Theorem (SAT) test for two OBBs.

    Tests 15 potential separating axes:
      - 3 axes of box A
      - 3 axes of box B
      - 9 cross products of A's axes with B's axes

    If no separating axis is found, the boxes overlap.
    """
    d = Gf.Vec3d(b.center[0] - a.center[0],
                 b.center[1] - a.center[1],
                 b.center[2] - a.center[2])

    def _dot(u, v):
        return float(u[0]*v[0] + u[1]*v[1] + u[2]*v[2])

    def _cross(u, v):
        return Gf.Vec3d(
            u[1]*v[2] - u[2]*v[1],
            u[2]*v[0] - u[0]*v[2],
            u[0]*v[1] - u[1]*v[0],
        )

    def _separated_on_axis(axis):
        """Check if axis separates the two OBBs."""
        axis_len = axis.GetLength()
        if axis_len < 1e-10:
            return False  # degenerate axis, skip
        ax = axis / axis_len

        # Project half-extents of A onto the axis
        ra = sum(a.half[i] * abs(_dot(a.axes[i], ax)) for i in range(3))
        # Project half-extents of B onto the axis
        rb = sum(b.half[i] * abs(_dot(b.axes[i], ax)) for i in range(3))
        # Distance between centers projected onto the axis
        dist = abs(_dot(d, ax))

        return dist > ra + rb

    # Test A's 3 axes
    for i in range(3):
        if _separated_on_axis(a.axes[i]):
            return False

    # Test B's 3 axes
    for i in range(3):
        if _separated_on_axis(b.axes[i]):
            return False

    # Test 9 cross products
    for i in range(3):
        for j in range(3):
            axis = _cross(a.axes[i], b.axes[j])
            if _separated_on_axis(axis):
                return False

    return True


def _expand_obb(obb: OBB, distance: float) -> OBB:
    """Expand an OBB by adding distance to each half-extent."""
    return OBB(
        center=obb.center,
        axes=list(obb.axes),
        half=[h + distance for h in obb.half],
    )


def _obb_projection_radius(box: OBB, axis: Gf.Vec3d) -> float:
    """Projected half-size of an OBB onto an arbitrary axis."""
    return sum(
        box.half[i] * abs(float(box.axes[i][0] * axis[0] + box.axes[i][1] * axis[1] + box.axes[i][2] * axis[2]))
        for i in range(3)
    )


def _obb_signed_axis_gap(a: OBB, b: OBB, axis: Gf.Vec3d) -> float:
    """
    Signed separation of two OBB projections on one axis.

    Positive means a gap. Negative means overlap depth.
    """
    axis_len = axis.GetLength()
    if axis_len < 1e-10:
        return 0.0

    ax = axis / axis_len
    delta = Gf.Vec3d(
        b.center[0] - a.center[0],
        b.center[1] - a.center[1],
        b.center[2] - a.center[2],
    )
    center_dist = abs(float(delta[0] * ax[0] + delta[1] * ax[1] + delta[2] * ax[2]))
    return center_dist - _obb_projection_radius(a, ax) - _obb_projection_radius(b, ax)


def _obb_has_contact_signature(frame_box: OBB, other_box: OBB, tolerance: float) -> bool:
    """
    Heuristic for attachment-like adjacency.

    A connected object is usually close on at most one principal axis while
    maintaining meaningful overlap on the other two. This rejects many
    diagonal or corner-near false positives that pass an expanded-OBB test.
    """
    if tolerance < 0.0:
        tolerance = 0.0

    meaningful_overlaps = 0
    for axis in frame_box.axes:
        signed_gap = _obb_signed_axis_gap(frame_box, other_box, axis)
        if signed_gap > tolerance:
            return False

        if signed_gap < 0.0:
            overlap = -signed_gap
            frame_extent = 2.0 * _obb_projection_radius(frame_box, axis)
            other_extent = 2.0 * _obb_projection_radius(other_box, axis)
            min_extent = min(frame_extent, other_extent)
            required_overlap = max(1.0, min_extent * 0.1, min(tolerance * 0.5, 5.0))
            if overlap >= required_overlap:
                meaningful_overlaps += 1

    return meaningful_overlaps >= 2


def _obb_looks_adjacent(a: OBB, b: OBB, tolerance: float) -> bool:
    """
    Stricter adjacency check than simple expanded-OBB overlap.

    Accept from either object's local frame so we do not bias too heavily
    toward the reference orientation for slender or rotated neighbors.
    """
    return _obb_has_contact_signature(a, b, tolerance) or _obb_has_contact_signature(b, a, tolerance)


# ---------------------------------------------------------------------------
# Spatial Envelope — find objects inside a region
# ---------------------------------------------------------------------------

def query_objects_in_box(
    box_min: Gf.Vec3d,
    box_max: Gf.Vec3d,
    filter_type: str = "Xform",
    max_results: int = 200,
) -> Dict[str, Any]:
    """
    Find all objects whose bounding box intersects the given axis-aligned box.

    Args:
        box_min: Minimum corner of the query box (x, y, z)
        box_max: Maximum corner of the query box (x, y, z)
        filter_type: Only include prims of this USD type ("Xform" for assemblies)
        max_results: Cap the number of results

    Returns:
        {"ok": True, "results": [...], "count": N}
    """
    t0 = time.perf_counter()

    ctx = omni.usd.get_context()
    stage = ctx.get_stage() if ctx else None
    if stage is None:
        return {"ok": False, "error": "no_stage", "results": [], "count": 0}

    query_box = Gf.Range3d(box_min, box_max)
    bbox_cache = _get_bbox_cache()

    results: List[Dict[str, Any]] = []

    for prim in stage.Traverse():
        if not prim.IsActive() or not prim.IsDefined():
            continue
        if filter_type and str(prim.GetTypeName()) != filter_type:
            continue

        aabb = _compute_world_aabb(prim, bbox_cache)
        if aabb is None:
            continue

        # Check intersection: two AABBs intersect if they overlap on all 3 axes
        if not _boxes_intersect(query_box, aabb):
            continue

        prim_path = str(prim.GetPath())
        results.append({
            "prim_path": prim_path,
            "name": prim.GetName(),
            "bbox_min": [aabb.GetMin()[i] for i in range(3)],
            "bbox_max": [aabb.GetMax()[i] for i in range(3)],
        })

        if len(results) >= max_results:
            break

    elapsed = time.perf_counter() - t0
    print(f"[spatial] query_objects_in_box found {len(results)} results in {elapsed:.3f}s")

    return {
        "ok": True,
        "results": results,
        "count": len(results),
        "affected_paths": [r["prim_path"] for r in results],
    }


def query_objects_in_sphere(
    center: Gf.Vec3d,
    radius: float,
    filter_type: str = "Xform",
    max_results: int = 200,
) -> Dict[str, Any]:
    """
    Find all objects whose bounding box intersects a sphere.

    Args:
        center: Center of the query sphere
        radius: Radius of the query sphere
        filter_type: USD type filter
        max_results: Cap the number of results
    """
    t0 = time.perf_counter()

    ctx = omni.usd.get_context()
    stage = ctx.get_stage() if ctx else None
    if stage is None:
        return {"ok": False, "error": "no_stage", "results": [], "count": 0}

    bbox_cache = _get_bbox_cache()
    results: List[Dict[str, Any]] = []

    for prim in stage.Traverse():
        if not prim.IsActive() or not prim.IsDefined():
            continue
        if filter_type and str(prim.GetTypeName()) != filter_type:
            continue

        aabb = _compute_world_aabb(prim, bbox_cache)
        if aabb is None:
            continue

        # Check sphere-AABB intersection
        if not _sphere_intersects_box(center, radius, aabb):
            continue

        prim_path = str(prim.GetPath())
        results.append({
            "prim_path": prim_path,
            "name": prim.GetName(),
            "bbox_min": [aabb.GetMin()[i] for i in range(3)],
            "bbox_max": [aabb.GetMax()[i] for i in range(3)],
        })

        if len(results) >= max_results:
            break

    elapsed = time.perf_counter() - t0
    print(f"[spatial] query_objects_in_sphere found {len(results)} results in {elapsed:.3f}s")

    return {
        "ok": True,
        "results": results,
        "count": len(results),
        "affected_paths": [r["prim_path"] for r in results],
    }


def _promote_to_assembly(stage, prim_path: str) -> str:
    """
    Walk up from a prim path to find the top-level assembly — the highest
    ancestor that is a direct child of the scene's main grouping level.

    For a path like /P1_Left/LHC_P1L/LHC_P1L/MBXWB4L1_1/ST.../Mesh,
    this returns /P1_Left/LHC_P1L/LHC_P1L/MBXWB4L1_1 — the equipment-level
    assembly that sits alongside other equipment in the tunnel.

    Heuristic: walk up until the parent has many children (>5),
    indicating it's a container/grouping level, not a sub-assembly.
    Fall back to depth-based: return the prim at depth 4
    (e.g. /Root/Group/SubGroup/Equipment).
    """
    from pxr import Sdf

    parts = prim_path.strip("/").split("/")

    # Try to find the assembly level: walk up and find the deepest ancestor
    # whose parent has many siblings (equipment container level)
    best_path = prim_path
    current = Sdf.Path(prim_path)

    while current and not current.IsAbsoluteRootPath():
        parent = current.GetParentPath()
        if not parent or parent.IsAbsoluteRootPath():
            break

        parent_prim = stage.GetPrimAtPath(parent)
        if parent_prim and parent_prim.IsValid():
            child_count = len(parent_prim.GetChildren())
            if child_count > 5:
                # This parent is a container — current is an assembly
                best_path = current.pathString
                break

        current = parent

    # Fallback: if we didn't find a container, use depth 4
    if best_path == prim_path and len(parts) > 4:
        best_path = "/" + "/".join(parts[:4])

    return best_path


def query_objects_near_prim(
    reference_prim_path: str,
    expand_distance: float = 0.0,
    filter_type: str = "Xform",
    max_results: int = 200,
    require_contact_signature: bool = False,
) -> Dict[str, Any]:
    """
    Find assembly-level objects near a reference object.

    Strategy for performance:
      1. Promote the reference to its top-level assembly
      2. Compute the reference assembly's bbox
      3. Use the catalog (pre-indexed) to get candidate prim paths —
         much smaller set than the full stage
      4. For each catalog item, compute bbox and check intersection
      5. Skip children/descendants of the reference

    Args:
        reference_prim_path: Prim path of any prim (will be promoted to assembly)
        expand_distance: How much to expand the reference bbox in all directions.
        filter_type: USD type filter (not used — catalog items are the filter)
        max_results: Cap the number of results
        require_contact_signature: If True, keep only candidates that still
            look like direct attachments after the broad OBB overlap check.
    """
    t0 = time.perf_counter()

    ctx = omni.usd.get_context()
    stage = ctx.get_stage() if ctx else None
    if stage is None:
        return {"ok": False, "error": "no_stage", "results": [], "count": 0}

    # Promote to assembly level
    assembly_path = _promote_to_assembly(stage, reference_prim_path)
    assembly_prim = stage.GetPrimAtPath(assembly_path)
    if not assembly_prim or not assembly_prim.IsValid():
        return {"ok": False, "error": "invalid_reference_prim", "results": [], "count": 0}

    bbox_cache = _get_bbox_cache()

    # Compute OBB for the reference assembly (tight, oriented)
    ref_obb = _compute_obb(assembly_prim, bbox_cache)
    if ref_obb is None:
        return {"ok": False, "error": "no_bounds_for_reference", "results": [], "count": 0}

    # Expanded OBB for the query
    ref_obb_expanded = _expand_obb(ref_obb, expand_distance)

    # Also compute AABB for a fast pre-filter (skip obviously distant items)
    ref_aabb = _compute_world_aabb(assembly_prim, bbox_cache)
    if ref_aabb is None:
        return {"ok": False, "error": "no_bounds_for_reference", "results": [], "count": 0}

    expand = Gf.Vec3d(expand_distance, expand_distance, expand_distance)
    query_aabb = Gf.Range3d(ref_aabb.GetMin() - expand, ref_aabb.GetMax() + expand)

    # Use the catalog for candidate paths — much faster than stage.Traverse()
    from .catalog_service import load_catalog_for_stage
    catalog = load_catalog_for_stage()
    if not catalog:
        return {"ok": False, "error": "no_catalog", "results": [], "count": 0}

    items = catalog.get("items", [])

    results: List[Dict[str, Any]] = []
    bbox_checks = 0
    obb_checks = 0

    for item in items:
        prim_path = item.get("prim_path")
        if not prim_path:
            continue

        # Skip the reference assembly and anything inside it
        if prim_path == assembly_path or prim_path.startswith(assembly_path + "/"):
            continue

        # Skip ancestors of the reference
        if assembly_path.startswith(prim_path + "/"):
            continue

        # Skip items that are children of an already-matched item
        # (we want the highest-level match, not sub-parts)
        already_covered = False
        for r in results:
            if prim_path.startswith(r["prim_path"] + "/"):
                already_covered = True
                break
        if already_covered:
            continue

        # Compute AABB first (cheap) as a pre-filter
        prim = stage.GetPrimAtPath(prim_path)
        if not prim or not prim.IsValid():
            continue

        aabb = _compute_world_aabb(prim, bbox_cache)
        if aabb is None:
            continue
        bbox_checks += 1

        # Fast AABB pre-filter — skip if AABBs don't even overlap
        if not _boxes_intersect(query_aabb, aabb):
            continue

        # --- Reject containment relationships ---
        if _box_contains(aabb, ref_aabb) or _box_contains(ref_aabb, aabb):
            continue

        # Reject vastly larger objects (containers/buildings)
        ref_vol = _box_volume(ref_aabb)
        cand_vol = _box_volume(aabb)
        if ref_vol > 0 and cand_vol > ref_vol * 50.0:
            continue

        # Precise OBB intersection test (tight, oriented boxes)
        cand_obb = _compute_obb(prim, bbox_cache)
        if cand_obb is None:
            continue
        obb_checks += 1

        if not _obb_intersects_obb(ref_obb_expanded, cand_obb):
            continue

        if require_contact_signature and not _obb_looks_adjacent(ref_obb, cand_obb, expand_distance):
            continue

        # Check if a parent of this item is already in results — if so,
        # skip this one (prefer the higher-level match)
        parent_already = False
        for r in results:
            if prim_path.startswith(r["prim_path"] + "/"):
                parent_already = True
                break
        if parent_already:
            continue

        # Remove any children of this item that were already added
        results = [r for r in results if not r["prim_path"].startswith(prim_path + "/")]

        dist = _box_to_box_distance(ref_aabb, aabb)

        results.append({
            "prim_path": prim_path,
            "name": prim.GetName(),
            "distance": round(dist, 1),
            "bbox_min": [aabb.GetMin()[i] for i in range(3)],
            "bbox_max": [aabb.GetMax()[i] for i in range(3)],
        })

    # Sort by distance
    results.sort(key=lambda r: r["distance"])
    results = results[:max_results]

    elapsed = time.perf_counter() - t0
    print(
        f"[spatial] query_objects_near_prim({reference_prim_path} → {assembly_path}) "
        f"expand={expand_distance} aabb_checks={bbox_checks} obb_checks={obb_checks} "
        f"found {len(results)} results in {elapsed:.3f}s"
    )

    return {
        "ok": True,
        "reference": assembly_path,
        "results": results,
        "count": len(results),
        "affected_paths": [r["prim_path"] for r in results],
    }

    # Sort by distance
    results.sort(key=lambda r: r["distance"])
    results = results[:max_results]

    elapsed = time.perf_counter() - t0
    print(
        f"[spatial] query_objects_near_prim({reference_prim_path} → {assembly_path}) "
        f"expand={expand_distance} found {len(results)} sibling results in {elapsed:.3f}s"
    )

    return {
        "ok": True,
        "reference": assembly_path,
        "results": results,
        "count": len(results),
        "affected_paths": [r["prim_path"] for r in results],
    }


# ---------------------------------------------------------------------------
# Adjacency — find directly connected/touching objects
# ---------------------------------------------------------------------------

def query_adjacent_objects(
    reference_prim_path: str,
    tolerance: float = 50.0,
    filter_type: str = "Xform",
    max_results: int = 100,
) -> Dict[str, Any]:
    """
    Find objects that are adjacent to (touching or very close to) the
    reference object.

    In the absence of topological connectivity data in USD, adjacency is
    approximated by spatial proximity: objects whose bounding box is within
    `tolerance` distance of the reference object's bounding box.

    A small tolerance (e.g. 50mm in a mm-scale scene) catches objects that
    physically touch.  A larger tolerance catches objects that are nearby
    but not necessarily touching.

    Args:
        reference_prim_path: Prim path of the reference object
        tolerance: Maximum distance between bounding boxes to be "adjacent"
        filter_type: USD type filter
        max_results: Cap the number of results
    """
    t0 = time.perf_counter()

    ctx = omni.usd.get_context()
    stage = ctx.get_stage() if ctx else None
    if stage is None:
        return {"ok": False, "error": "no_stage", "results": [], "count": 0}

    selected_prim = stage.GetPrimAtPath(reference_prim_path)
    if not selected_prim or not selected_prim.IsValid():
        return {"ok": False, "error": "invalid_reference_prim", "results": [], "count": 0}

    reference_prim = _find_parent_with_plm(selected_prim) or selected_prim
    reference_path = str(reference_prim.GetPath())

    parent = reference_prim.GetParent()
    if not parent or not parent.IsValid():
        return {
            "ok": True,
            "reference": reference_path,
            "results": [],
            "count": 0,
            "affected_paths": [],
        }

    bbox_cache = _get_bbox_cache()

    ref_aabb = _compute_world_aabb(reference_prim, bbox_cache)
    if ref_aabb is None:
        return {"ok": False, "error": "no_bounds_for_reference", "results": [], "count": 0}

    ref_obb = _compute_obb(reference_prim, bbox_cache)
    if ref_obb is None:
        return {"ok": False, "error": "no_bounds_for_reference", "results": [], "count": 0}

    ref_obb_expanded = _expand_obb(ref_obb, tolerance)
    expand = Gf.Vec3d(tolerance, tolerance, tolerance)
    query_aabb = Gf.Range3d(ref_aabb.GetMin() - expand, ref_aabb.GetMax() + expand)

    results: List[Dict[str, Any]] = []
    aabb_checks = 0
    obb_checks = 0

    for child in parent.GetChildren():
        if not child.IsActive() or not child.IsDefined():
            continue

        child_path = str(child.GetPath())
        if child_path == reference_path:
            continue

        if filter_type and str(child.GetTypeName()) != filter_type and not _has_plm_info(child):
            continue

        cand_aabb = _compute_world_aabb(child, bbox_cache)
        if cand_aabb is None:
            continue
        aabb_checks += 1

        if not _boxes_intersect(query_aabb, cand_aabb):
            continue

        cand_obb = _compute_obb(child, bbox_cache)
        if cand_obb is None:
            continue
        obb_checks += 1

        if not _obb_intersects_obb(ref_obb_expanded, cand_obb):
            continue

        dist = _box_to_box_distance(ref_aabb, cand_aabb)
        results.append({
            "prim_path": child_path,
            "name": child.GetName(),
            "distance": round(dist, 1),
            "bbox_min": [cand_aabb.GetMin()[i] for i in range(3)],
            "bbox_max": [cand_aabb.GetMax()[i] for i in range(3)],
        })

    results.sort(key=lambda r: r["distance"])
    results = results[:max_results]

    elapsed = time.perf_counter() - t0
    print(
        f"[spatial] query_adjacent_objects({reference_prim_path} → {reference_path}) "
        f"tol={tolerance} parent={parent.GetPath()} "
        f"aabb_checks={aabb_checks} obb_checks={obb_checks} "
        f"found {len(results)} results in {elapsed:.3f}s"
    )

    return {
        "ok": True,
        "reference": reference_path,
        "results": results,
        "count": len(results),
        "affected_paths": [r["prim_path"] for r in results],
    }


# ---------------------------------------------------------------------------
# Sibling query — find objects that share the same parent
# ---------------------------------------------------------------------------

def query_siblings(
    reference_prim_path: str,
    max_results: int = 200,
) -> Dict[str, Any]:
    """
    Find all sibling prims (same parent) of the reference prim.
    This is a structural/hierarchy connectivity query.
    """
    ctx = omni.usd.get_context()
    stage = ctx.get_stage() if ctx else None
    if stage is None:
        return {"ok": False, "error": "no_stage", "results": [], "count": 0}

    ref_prim = stage.GetPrimAtPath(reference_prim_path)
    if not ref_prim or not ref_prim.IsValid():
        return {"ok": False, "error": "invalid_reference_prim", "results": [], "count": 0}

    parent = ref_prim.GetParent()
    if not parent or not parent.IsValid():
        return {"ok": True, "results": [], "count": 0, "affected_paths": []}

    results: List[Dict[str, Any]] = []
    for child in parent.GetChildren():
        child_path = str(child.GetPath())
        if child_path == reference_prim_path:
            continue
        if not child.IsActive():
            continue

        results.append({
            "prim_path": child_path,
            "name": child.GetName(),
            "type": str(child.GetTypeName()),
        })

        if len(results) >= max_results:
            break

    return {
        "ok": True,
        "reference": reference_prim_path,
        "parent": str(parent.GetPath()),
        "results": results,
        "count": len(results),
        "affected_paths": [r["prim_path"] for r in results],
    }


# ---------------------------------------------------------------------------
# Geometry helpers
# ---------------------------------------------------------------------------

def _boxes_intersect(a: Gf.Range3d, b: Gf.Range3d) -> bool:
    """Check if two axis-aligned bounding boxes overlap."""
    a_min, a_max = a.GetMin(), a.GetMax()
    b_min, b_max = b.GetMin(), b.GetMax()
    return (
        a_min[0] <= b_max[0] and a_max[0] >= b_min[0] and
        a_min[1] <= b_max[1] and a_max[1] >= b_min[1] and
        a_min[2] <= b_max[2] and a_max[2] >= b_min[2]
    )


def _sphere_intersects_box(center: Gf.Vec3d, radius: float, box: Gf.Range3d) -> bool:
    """Check if a sphere intersects an AABB."""
    # Find the closest point on the box to the sphere center
    closest = Gf.Vec3d(
        max(box.GetMin()[0], min(center[0], box.GetMax()[0])),
        max(box.GetMin()[1], min(center[1], box.GetMax()[1])),
        max(box.GetMin()[2], min(center[2], box.GetMax()[2])),
    )
    dist_sq = (closest - center).GetLengthSq()
    return dist_sq <= radius * radius


def _box_to_box_distance(a: Gf.Range3d, b: Gf.Range3d) -> float:
    """
    Compute the minimum distance between two AABBs.
    Returns 0 if they overlap.
    """
    dist_sq = 0.0
    for i in range(3):
        a_min, a_max = a.GetMin()[i], a.GetMax()[i]
        b_min, b_max = b.GetMin()[i], b.GetMax()[i]

        if a_max < b_min:
            gap = b_min - a_max
            dist_sq += gap * gap
        elif b_max < a_min:
            gap = a_min - b_max
            dist_sq += gap * gap

    return dist_sq ** 0.5


def _box_contains(outer: Gf.Range3d, inner: Gf.Range3d) -> bool:
    """Check if outer fully contains inner on all 3 axes."""
    return (
        outer.GetMin()[0] <= inner.GetMin()[0] and outer.GetMax()[0] >= inner.GetMax()[0] and
        outer.GetMin()[1] <= inner.GetMin()[1] and outer.GetMax()[1] >= inner.GetMax()[1] and
        outer.GetMin()[2] <= inner.GetMin()[2] and outer.GetMax()[2] >= inner.GetMax()[2]
    )


def _box_volume(box: Gf.Range3d) -> float:
    """Compute the volume of an AABB."""
    size = box.GetMax() - box.GetMin()
    return abs(float(size[0])) * abs(float(size[1])) * abs(float(size[2]))
