"""Build a simplified 2D minimap plan directly from the loaded USD stage.

The plan is derived from world-space bounding boxes of meaningful prims and
projected to a top view. The up axis is detected from the stage:
- Z-up  -> plan uses X/Y
- Y-up  -> plan uses X/Z

All plan coordinates returned by this module are in metres.
All world coordinates passed in / returned out remain in the stage's native
units (e.g. mm if metersPerUnit = 0.001).
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import Dict, Iterable, List, Optional, Tuple

import omni.usd
from pxr import Usd, UsdGeom

logger = logging.getLogger(__name__)


@dataclass
class PlanItem:
    prim_path: str
    label: str
    category: str
    rect_xy: tuple[float, float, float, float]  # min_x, min_y, max_x, max_y in metres


class StagePlanProvider:
    """Scene-backed minimap data provider."""

    MIN_SIDE_M = 0.50
    MIN_AREA_M2 = 1.00
    PARENT_SIMILARITY_TOL_M = 0.05

    def __init__(self):
        self._stage = omni.usd.get_context().get_stage()
        self._items: list[PlanItem] = []
        self._items_by_group: dict[str, list[PlanItem]] = {}
        self._full_extent: tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0)
        self._meters_per_unit: float = 1.0
        self._up_axis: str = "Z"
        self._world_axis_u = 0
        self._world_axis_v = 1
        self._world_axis_up = 2
        self._rotate_plan_90: bool = False
        self._rotated_full_extent: tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0)

        if self._stage is not None:
            self._meters_per_unit = float(UsdGeom.GetStageMetersPerUnit(self._stage) or 1.0)
            self._up_axis = str(UsdGeom.GetStageUpAxis(self._stage) or "Z").upper()
            self._configure_axes()
            self._build()

    @property
    def full_extent(self) -> tuple[float, float, float, float]:
        return self._rotated_full_extent if self._rotate_plan_90 else self._full_extent

    @property
    def up_axis(self) -> str:
        return self._up_axis

    @property
    def has_stage(self) -> bool:
        return self._stage is not None

    def get_groups(self) -> list[tuple[str, int]]:
        return sorted(
            ((name, len(items)) for name, items in self._items_by_group.items()),
            key=lambda x: x[0].lower(),
        )

    def get_rects(
        self,
        group_set: set[str],
        min_x: Optional[float] = None,
        min_y: Optional[float] = None,
        max_x: Optional[float] = None,
        max_y: Optional[float] = None,
    ) -> dict[str, list[PlanItem]]:
        """Return plan items by group, optionally spatially filtered in plan metres."""
        out: dict[str, list[PlanItem]] = {}
        use_filter = None not in (min_x, min_y, max_x, max_y)

        for group_name in sorted(group_set):
            items = self._items_by_group.get(group_name, [])
            if not use_filter:
                out[group_name] = list(items)
                continue

            filtered = []
            for item in items:
                ix0, iy0, ix1, iy1 = item.rect_xy
                if ix1 < min_x or ix0 > max_x or iy1 < min_y or iy0 > max_y:
                    continue
                filtered.append(item)
            out[group_name] = filtered

        return out

    def world_to_plan(self, world_xyz_stage_units: tuple[float, float, float]) -> tuple[float, float]:
        x_m = float(world_xyz_stage_units[self._world_axis_u]) * self._meters_per_unit
        y_m = float(world_xyz_stage_units[self._world_axis_v]) * self._meters_per_unit

        if self._rotate_plan_90:
            return self._rotate_point_90(x_m, y_m)

        return x_m, y_m

    def world_vec_to_plan(self, world_vec_stage_units: tuple[float, float, float]) -> tuple[float, float]:
        u = float(world_vec_stage_units[self._world_axis_u])
        v = float(world_vec_stage_units[self._world_axis_v])

        if self._rotate_plan_90:
            return (v, -u)

        return (u, v)

    def plan_to_world_keep_up(
        self,
        plan_x_m: float,
        plan_y_m: float,
        current_world_xyz_stage_units: tuple[float, float, float],
    ) -> tuple[float, float, float]:
        if self._rotate_plan_90:
            # inverse of (x, y) -> (y, -x)
            src_x_m = -plan_y_m
            src_y_m = plan_x_m
        else:
            src_x_m = plan_x_m
            src_y_m = plan_y_m

        out = list(current_world_xyz_stage_units)
        out[self._world_axis_u] = src_x_m / self._meters_per_unit
        out[self._world_axis_v] = src_y_m / self._meters_per_unit
        return float(out[0]), float(out[1]), float(out[2])
    
    def _finalize_orientation(self):
        x0, y0, x1, y1 = self._full_extent
        w = x1 - x0
        h = y1 - y0

        self._rotate_plan_90 = h > w * 1.2

        if self._rotate_plan_90:
            rotated_items_by_group = {}
            all_x = []
            all_y = []

            for group_name, items in self._items_by_group.items():
                new_items = []
                for item in items:
                    rx0, ry0, rx1, ry1 = self._rotate_rect_90(item.rect_xy)
                    new_item = PlanItem(
                        prim_path=item.prim_path,
                        label=item.label,
                        category=item.category,
                        rect_xy=(rx0, ry0, rx1, ry1),
                    )
                    new_items.append(new_item)
                    all_x.extend([rx0, rx1])
                    all_y.extend([ry0, ry1])

                rotated_items_by_group[group_name] = new_items

            self._items_by_group = rotated_items_by_group
            self._items = [it for group_items in rotated_items_by_group.values() for it in group_items]

            if self._items:
                self._rotated_full_extent = (min(all_x), min(all_y), max(all_x), max(all_y))
            else:
                self._rotated_full_extent = (0.0, 0.0, 1.0, 1.0)
        else:
            self._rotated_full_extent = self._full_extent


    def _rotate_rect_90(self, rect: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
        x0, y0, x1, y1 = rect

        pts = [
            self._rotate_point_90(x0, y0),
            self._rotate_point_90(x1, y0),
            self._rotate_point_90(x1, y1),
            self._rotate_point_90(x0, y1),
        ]

        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return (min(xs), min(ys), max(xs), max(ys))


    def _rotate_point_90(self, x: float, y: float) -> tuple[float, float]:
        # 90° clockwise: (x, y) -> (y, -x)
        return (y, -x)

    # ------------------------------------------------------------------
    # Internal build
    # ------------------------------------------------------------------

    def _configure_axes(self):
        if self._up_axis == "Y":
            # top view = X/Z
            self._world_axis_u = 0
            self._world_axis_v = 2
            self._world_axis_up = 1
        else:
            # default Z-up => top view = X/Y
            self._world_axis_u = 0
            self._world_axis_v = 1
            self._world_axis_up = 2

    def _build(self):
        if self._stage is None:
            return

        bbox_cache = UsdGeom.BBoxCache(
            Usd.TimeCode.Default(),
            includedPurposes=[UsdGeom.Tokens.default_, UsdGeom.Tokens.render, UsdGeom.Tokens.proxy],
            useExtentsHint=True,
            ignoreVisibility=False,
        )

        items: list[PlanItem] = []
        items_by_group: dict[str, list[PlanItem]] = {}
        all_x: list[float] = []
        all_y: list[float] = []
        rect_by_path: dict[str, tuple[float, float, float, float]] = {}

        for prim in self._stage.Traverse():
            if not self._is_candidate_prim(prim):
                continue

            rect = self._compute_plan_rect_m(prim, bbox_cache)
            if rect is None:
                continue

            parent = prim.GetParent()
            parent_rect = rect_by_path.get(str(parent.GetPath())) if parent and parent.IsValid() else None
            if parent_rect and self._rects_almost_equal(rect, parent_rect):
                continue

            category = self._classify_prim(prim)
            item = PlanItem(
                prim_path=str(prim.GetPath()),
                label=prim.GetName(),
                category=category,
                rect_xy=rect,
            )
            items.append(item)
            items_by_group.setdefault(category, []).append(item)
            rect_by_path[str(prim.GetPath())] = rect

            x0, y0, x1, y1 = rect
            all_x.extend([x0, x1])
            all_y.extend([y0, y1])

        self._items = items
        self._items_by_group = items_by_group

        if items:
            self._full_extent = (min(all_x), min(all_y), max(all_x), max(all_y))
        else:
            self._full_extent = (0.0, 0.0, 1.0, 1.0)

        self._finalize_orientation()

        logger.info(
            "StagePlanProvider built %d plan items across %d groups, extent=%s, up_axis=%s, meters_per_unit=%s",
            len(self._items),
            len(self._items_by_group),
            self._full_extent,
            self._up_axis,
            self._meters_per_unit,
        )

    def _is_candidate_prim(self, prim) -> bool:
        if prim is None or not prim.IsValid() or not prim.IsActive():
            return False
        if not prim.IsDefined() or prim.IsPseudoRoot():
            return False

        type_name = prim.GetTypeName()
        if type_name not in ("Xform", "Scope"):
            return False

        # Ignore empty organizational nodes.
        if not any(True for _ in prim.GetChildren()):
            return False

        path_lower = str(prim.GetPath()).lower()
        if any(tok in path_lower for tok in ("/materials", "/looks", "/prototypes", "/lights", "/cameras")):
            return False

        imageable = UsdGeom.Imageable(prim)
        if imageable:
            try:
                visibility = imageable.ComputeVisibility(Usd.TimeCode.Default())
                if visibility == UsdGeom.Tokens.invisible:
                    return False
            except Exception:
                pass

        return True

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

            w = x1 - x0
            h = y1 - y0
            if w < self.MIN_SIDE_M or h < self.MIN_SIDE_M:
                return None
            if w * h < self.MIN_AREA_M2:
                return None

            return x0, y0, x1, y1
        except Exception:
            logger.debug("Failed to compute bbox for %s", prim.GetPath(), exc_info=True)
            return None

    def _rects_almost_equal(
        self,
        a: tuple[float, float, float, float],
        b: tuple[float, float, float, float],
    ) -> bool:
        return (
            abs(a[0] - b[0]) <= self.PARENT_SIMILARITY_TOL_M
            and abs(a[1] - b[1]) <= self.PARENT_SIMILARITY_TOL_M
            and abs(a[2] - b[2]) <= self.PARENT_SIMILARITY_TOL_M
            and abs(a[3] - b[3]) <= self.PARENT_SIMILARITY_TOL_M
        )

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
