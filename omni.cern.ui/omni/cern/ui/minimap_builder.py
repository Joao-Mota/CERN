from __future__ import annotations

from dataclasses import dataclass, asdict
import json
import logging
import math
import os
from typing import Optional

import omni.usd
from pxr import Usd, UsdGeom, Gf

logger = logging.getLogger(__name__)


@dataclass
class MinimapGeomItem:
    prim_path: str
    label: str
    group: str
    geom_type: str  # "polygon"
    points: list[list[float]]


class MinimapBuilder:
    """
    Build a sidecar minimap JSON from the currently loaded USD stage.

    First version:
    - uses projected geometry points derived from descendant bounds
    - computes convex hull footprints
    - stores simplified 2D polygons
    """

    MIN_SIDE_M = 0.50
    MIN_AREA_M2 = 1.00
    MAX_DESCENDANT_DEPTH = 4
    MAX_POINT_SAMPLES_PER_PRIM = 2000
    HULL_MIN_POINTS = 3
    ROTATE_THRESHOLD = 1.2
    SIMPLIFY_EPS_M = 0.20

    def __init__(self):
        self._stage = omni.usd.get_context().get_stage()
        self._meters_per_unit = 1.0
        self._up_axis = "Z"
        self._world_axis_u = 0
        self._world_axis_v = 1
        self._world_axis_up = 2

        if self._stage is not None:
            self._meters_per_unit = float(UsdGeom.GetStageMetersPerUnit(self._stage) or 1.0)
            self._up_axis = str(UsdGeom.GetStageUpAxis(self._stage) or "Z").upper()
            self._configure_axes()

    def build_to_json(self, output_path: str) -> dict:
        if self._stage is None:
            raise RuntimeError("No USD stage is currently loaded")

        bbox_cache = UsdGeom.BBoxCache(
            Usd.TimeCode.Default(),
            includedPurposes=[UsdGeom.Tokens.default_, UsdGeom.Tokens.render, UsdGeom.Tokens.proxy],
            useExtentsHint=True,
            ignoreVisibility=False,
        )

        items: list[MinimapGeomItem] = []
        all_x: list[float] = []
        all_y: list[float] = []

        for prim in self._stage.Traverse():
            if not self._is_candidate_root(prim):
                continue

            points_2d = self._collect_projected_points_for_prim(prim, bbox_cache)
            if len(points_2d) < self.HULL_MIN_POINTS:
                continue

            hull = self._convex_hull(points_2d)
            if len(hull) < 3:
                continue

            hull = self._simplify_closed_polygon(hull, self.SIMPLIFY_EPS_M)
            if len(hull) < 3:
                continue

            area = self._polygon_area(hull)
            if area < self.MIN_AREA_M2:
                continue

            xs = [p[0] for p in hull]
            ys = [p[1] for p in hull]
            w = max(xs) - min(xs)
            h = max(ys) - min(ys)
            if w < self.MIN_SIDE_M or h < self.MIN_SIDE_M:
                continue

            group = self._classify_prim(prim)
            item = MinimapGeomItem(
                prim_path=str(prim.GetPath()),
                label=prim.GetName(),
                group=group,
                geom_type="polygon",
                points=[[float(x), float(y)] for x, y in hull],
            )
            items.append(item)
            all_x.extend(xs)
            all_y.extend(ys)

        if not items:
            data = {
                "source_stage": self._get_stage_identifier(),
                "up_axis": self._up_axis,
                "rotate_plan_90": False,
                "extent": [0.0, 0.0, 1.0, 1.0],
                "items": [],
            }
            self._write_json(output_path, data)
            return data

        extent = [min(all_x), min(all_y), max(all_x), max(all_y)]
        rotate_plan_90 = self._should_rotate(extent)

        if rotate_plan_90:
            rotated_items = []
            rx_all = []
            ry_all = []
            for item in items:
                pts = [self._rotate_point_90(p[0], p[1]) for p in item.points]
                rotated_items.append(
                    MinimapGeomItem(
                        prim_path=item.prim_path,
                        label=item.label,
                        group=item.group,
                        geom_type=item.geom_type,
                        points=[[float(x), float(y)] for x, y in pts],
                    )
                )
                rx_all.extend([p[0] for p in pts])
                ry_all.extend([p[1] for p in pts])

            items = rotated_items
            extent = [min(rx_all), min(ry_all), max(rx_all), max(ry_all)]

        data = {
            "source_stage": self._get_stage_identifier(),
            "up_axis": self._up_axis,
            "rotate_plan_90": rotate_plan_90,
            "extent": extent,
            "items": [asdict(item) for item in items],
        }

        self._write_json(output_path, data)
        logger.info("Wrote minimap sidecar: %s (%d items)", output_path, len(items))
        return data

    # ------------------------------------------------------------------
    # Stage / prim selection
    # ------------------------------------------------------------------

    def _configure_axes(self):
        if self._up_axis == "Y":
            self._world_axis_u = 0
            self._world_axis_v = 2
            self._world_axis_up = 1
        else:
            self._world_axis_u = 0
            self._world_axis_v = 1
            self._world_axis_up = 2

    def _get_stage_identifier(self) -> str:
        try:
            root = self._stage.GetRootLayer()
            if root is not None and root.realPath:
                return root.realPath
            if root is not None and root.identifier:
                return root.identifier
        except Exception:
            pass
        return "unknown_stage"

    def _is_candidate_root(self, prim) -> bool:
        if prim is None or not prim.IsValid() or not prim.IsActive():
            return False
        if not prim.IsDefined() or prim.IsPseudoRoot():
            return False

        if prim.GetTypeName() not in ("Xform", "Scope"):
            return False

        path_lower = str(prim.GetPath()).lower()
        if any(tok in path_lower for tok in ("/materials", "/looks", "/prototypes", "/lights", "/cameras")):
            return False

        imageable = UsdGeom.Imageable(prim)
        if imageable:
            try:
                if imageable.ComputeVisibility(Usd.TimeCode.Default()) == UsdGeom.Tokens.invisible:
                    return False
            except Exception:
                pass

        if not any(True for _ in prim.GetChildren()):
            return False

        return True

    def _is_geometry_candidate(self, prim) -> bool:
        if prim is None or not prim.IsValid() or not prim.IsActive():
            return False
        if not prim.IsDefined():
            return False

        type_name = prim.GetTypeName()
        if type_name not in (
            "Mesh", "BasisCurves", "Cube", "Cylinder", "Sphere", "Cone",
            "Capsule", "Xform", "Scope"
        ):
            return False

        path_lower = str(prim.GetPath()).lower()
        if any(tok in path_lower for tok in ("/materials", "/looks", "/prototypes", "/lights", "/cameras")):
            return False

        imageable = UsdGeom.Imageable(prim)
        if imageable:
            try:
                if imageable.ComputeVisibility(Usd.TimeCode.Default()) == UsdGeom.Tokens.invisible:
                    return False
            except Exception:
                pass

        return True

    # ------------------------------------------------------------------
    # Geometry extraction
    # ------------------------------------------------------------------

    def _collect_projected_points_for_prim(self, prim, bbox_cache: UsdGeom.BBoxCache) -> list[tuple[float, float]]:
        points: list[tuple[float, float]] = []
        stack = [(child, 1) for child in prim.GetChildren()]

        while stack and len(points) < self.MAX_POINT_SAMPLES_PER_PRIM:
            node, depth = stack.pop()

            if depth > self.MAX_DESCENDANT_DEPTH:
                continue

            if self._is_geometry_candidate(node):
                rect = self._compute_plan_rect_m(node, bbox_cache)
                if rect is not None:
                    x0, y0, x1, y1 = rect
                    points.extend([
                        (x0, y0),
                        (x1, y0),
                        (x1, y1),
                        (x0, y1),
                    ])

            if depth < self.MAX_DESCENDANT_DEPTH:
                for child in node.GetChildren():
                    stack.append((child, depth + 1))

        if len(points) >= self.HULL_MIN_POINTS:
            return self._dedupe_points(points)

        # Fallback: use prim's own bbox corners
        rect = self._compute_plan_rect_m(prim, bbox_cache)
        if rect is None:
            return []

        x0, y0, x1, y1 = rect
        return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]

    def _compute_plan_rect_m(
        self,
        prim,
        bbox_cache: UsdGeom.BBoxCache,
    ) -> Optional[tuple[float, float, float, float]]:
        try:
            world_bound = bbox_cache.ComputeWorldBound(prim)
            aligned = world_bound.ComputeAlignedBox()
            if aligned.IsEmpty():
                return None

            mn = aligned.GetMin()
            mx = aligned.GetMax()

            x0 = float(mn[self._world_axis_u]) * self._meters_per_unit
            y0 = float(mn[self._world_axis_v]) * self._meters_per_unit
            x1 = float(mx[self._world_axis_u]) * self._meters_per_unit
            y1 = float(mx[self._world_axis_v]) * self._meters_per_unit

            if x1 < x0:
                x0, x1 = x1, x0
            if y1 < y0:
                y0, y1 = y1, y0

            return x0, y0, x1, y1
        except Exception:
            logger.debug("Failed bbox for %s", prim.GetPath(), exc_info=True)
            return None

    # ------------------------------------------------------------------
    # Geometry processing
    # ------------------------------------------------------------------

    def _dedupe_points(self, points: list[tuple[float, float]], tol: float = 0.01) -> list[tuple[float, float]]:
        out: list[tuple[float, float]] = []
        for p in points:
            if any(abs(p[0] - q[0]) <= tol and abs(p[1] - q[1]) <= tol for q in out):
                continue
            out.append(p)
        return out

    def _convex_hull(self, points: list[tuple[float, float]]) -> list[tuple[float, float]]:
        pts = sorted(set(points))
        if len(pts) <= 1:
            return pts

        def cross(o, a, b):
            return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

        lower = []
        for p in pts:
            while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
                lower.pop()
            lower.append(p)

        upper = []
        for p in reversed(pts):
            while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
                upper.pop()
            upper.append(p)

        return lower[:-1] + upper[:-1]

    def _simplify_closed_polygon(self, points: list[tuple[float, float]], eps: float) -> list[tuple[float, float]]:
        if len(points) < 4:
            return points

        changed = True
        pts = list(points)
        while changed and len(pts) >= 4:
            changed = False
            new_pts = []

            for i in range(len(pts)):
                prev_pt = pts[i - 1]
                cur_pt = pts[i]
                next_pt = pts[(i + 1) % len(pts)]

                if self._point_line_distance(cur_pt, prev_pt, next_pt) < eps:
                    changed = True
                    continue
                new_pts.append(cur_pt)

            if len(new_pts) >= 3:
                pts = new_pts
            else:
                break

        return pts

    def _point_line_distance(self, p, a, b) -> float:
        ax, ay = a
        bx, by = b
        px, py = p

        dx = bx - ax
        dy = by - ay
        if abs(dx) < 1e-9 and abs(dy) < 1e-9:
            return math.hypot(px - ax, py - ay)

        t = ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)
        proj_x = ax + t * dx
        proj_y = ay + t * dy
        return math.hypot(px - proj_x, py - proj_y)

    def _polygon_area(self, points: list[tuple[float, float]]) -> float:
        area = 0.0
        n = len(points)
        for i in range(n):
            x1, y1 = points[i]
            x2, y2 = points[(i + 1) % n]
            area += x1 * y2 - x2 * y1
        return abs(area) * 0.5

    def _should_rotate(self, extent: list[float]) -> bool:
        x0, y0, x1, y1 = extent
        w = x1 - x0
        h = y1 - y0
        return h > w * self.ROTATE_THRESHOLD

    def _rotate_point_90(self, x: float, y: float) -> tuple[float, float]:
        return (y, -x)

    # ------------------------------------------------------------------
    # Grouping
    # ------------------------------------------------------------------

    def _classify_prim(self, prim) -> str:
        name = prim.GetName().lower()
        path = str(prim.GetPath()).lower()

        if any(k in name or k in path for k in ("beam", "line", "pipe", "duct", "cable", "tray")):
            return "Linear systems"
        if any(k in name or k in path for k in ("magnet", "cryo", "cavity", "collimator")):
            return "Accelerator equipment"
        if any(k in name or k in path for k in ("wall", "slab", "floor", "ceiling", "tunnel", "building", "civil")):
            return "Civil structure"
        if any(k in name or k in path for k in ("rack", "cabinet", "panel", "control", "electrical")):
            return "Support equipment"
        return "Other"

    # ------------------------------------------------------------------
    # Output
    # ------------------------------------------------------------------

    def _write_json(self, output_path: str, data: dict):
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)