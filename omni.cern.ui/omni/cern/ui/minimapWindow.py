from __future__ import annotations

import logging
import math
import time
from typing import Optional

import omni.kit.app
import omni.ui as ui
from omni.ui import scene as sc

from . import _math
from .stage_plan_provider import StagePlanProvider

logger = logging.getLogger(__name__)

MIN_UPDATE_INTERVAL = 0.05
POSITION_THRESHOLD_STAGE_UNITS = 500.0
HEADING_COS_THRESHOLD = 0.9998
BASE_RECENTER_FRAC = 0.15

ZOOM_LEVELS = [25, 50, 100, 250, 500, 1000, 2000, 5000, 10000]
DEFAULT_ZOOM_M = 500
GROUP_LIST_MAX_HEIGHT = 160

_PALETTE = [
    [0.863, 0.863, 0.922, 1.0],
    [0.392, 0.667, 1.000, 1.0],
    [0.706, 0.863, 0.549, 1.0],
    [1.000, 0.706, 0.392, 1.0],
    [0.784, 0.549, 0.863, 1.0],
    [1.000, 0.549, 0.549, 1.0],
    [0.549, 0.863, 0.863, 1.0],
    [0.863, 0.784, 0.549, 1.0],
]

_CAM_COLOR = [0.0, 1.0, 0.392, 1.0]
_CAM_FOV_COLOR = [0.0, 1.0, 0.392, 0.55]
_CAM_DOT_R = 0.018
_CAM_FOV_LEN = 0.07
_CAM_FOV_HALF = math.radians(25.0)

_SCENE_MARGIN = 0.92


def _scale_translate_mat(scale_x, scale_y, tx, ty):
    return sc.Matrix44(*_math.scale_translate_values(scale_x, scale_y, tx, ty))


def _rotation_translate_mat(c, s, tx, ty, tz=0.1):
    return sc.Matrix44(*_math.rotation_translate_values(c, s, tx, ty, tz))


class MinimapWindow:
    def __init__(self, title="CERN Minimap"):
        self._window: Optional[ui.Window] = None
        self._title = title
        self._plan_provider: Optional[StagePlanProvider] = None
        self._scene_view: Optional[sc.SceneView] = None

        self._root_tf: Optional[sc.Transform] = None
        self._cam_xf: Optional[sc.Transform] = None
        self._group_shapes: dict[str, list] = {}
        self._group_colors: dict[str, list] = {}

        self._view_size_m: float = DEFAULT_ZOOM_M
        self._full_view: bool = False
        self._active_groups: set[str] = set()
        self._group_models: dict[str, ui.SimpleBoolModel] = {}

        self._scene_scale_x: float = 1.0
        self._scene_scale_y: float = 1.0
        self._scene_tx: float = 0.0
        self._scene_ty: float = 0.0

        self._update_sub = None
        self._last_update_time = 0.0
        self._last_cam_pos: Optional[tuple] = None
        self._last_cam_fwd: Optional[tuple] = None
        self._view_center_plan: Optional[tuple[float, float]] = None
        self._needs_view_update: bool = False

        self._group_stack: Optional[ui.VStack] = None
        self._groups_frame: Optional[ui.CollapsableFrame] = None
        self._status_label: Optional[ui.Label] = None
        self._zoom_label: Optional[ui.Label] = None

        self._build_ui()
        self._reload_from_stage()
        self._start_tracking()

    def _build_ui(self):
        self._window = ui.Window(
            self._title,
            width=640,
            height=520,
        )

        with self._window.frame:
            with ui.VStack(spacing=4):

                with ui.HStack(height=24, spacing=4):
                    ui.Button("Rebuild", width=70, height=24, clicked_fn=self._reload_from_stage)
                    ui.Spacer(width=4)
                    ui.Label("Groups", width=50)

                self._groups_frame = ui.CollapsableFrame(
                    "Groups", height=0, collapsed=False,
                )
                with self._groups_frame:
                    with ui.ScrollingFrame(height=GROUP_LIST_MAX_HEIGHT):
                        self._group_stack = ui.VStack(spacing=2)

                with ui.HStack(height=24, spacing=4):
                    ui.Label("Zoom:", width=38)
                    ui.Button(" - ", width=28, height=24, clicked_fn=self._zoom_out)
                    self._zoom_label = ui.Label(
                        self._zoom_text(),
                        width=80,
                        height=24,
                        alignment=ui.Alignment.CENTER,
                    )
                    ui.Button(" + ", width=28, height=24, clicked_fn=self._zoom_in)
                    ui.Button("Full", width=40, height=24, clicked_fn=self._zoom_full)

                self._scene_view = sc.SceneView(
                    aspect_ratio_policy=sc.AspectRatioPolicy.STRETCH,
                    height=ui.Fraction(1),
                )

                self._status_label = ui.Label("", height=16)

    def destroy(self):
        self._stop_tracking()
        if self._scene_view is not None:
            try:
                self._scene_view.scene.clear()
            except Exception:
                pass
        if self._window:
            self._window.destroy()
            self._window = None
        self._plan_provider = None
        self._scene_view = None

    def _zoom_text(self) -> str:
        if self._full_view:
            return "Full"
        if self._view_size_m >= 1000:
            return f"{self._view_size_m / 1000:.1f} km"
        return f"{self._view_size_m:.0f} m"

    def _update_zoom_label(self):
        if self._zoom_label:
            self._zoom_label.text = self._zoom_text()

    def _zoom_in(self):
        self._full_view = False
        for level in reversed(ZOOM_LEVELS):
            if level < self._view_size_m:
                self._view_size_m = level
                break
        self._update_zoom_label()
        self._needs_view_update = True

    def _zoom_out(self):
        self._full_view = False
        for level in ZOOM_LEVELS:
            if level > self._view_size_m:
                self._view_size_m = level
                break
        else:
            self._full_view = True
        self._update_zoom_label()
        self._needs_view_update = True

    def _zoom_full(self):
        self._full_view = True
        self._update_zoom_label()
        self._needs_view_update = True

    def _reload_from_stage(self):
        self._set_status("Building minimap from stage...")
        try:
            self._plan_provider = StagePlanProvider()
        except Exception as exc:
            logger.exception("Failed to build minimap from stage")
            self._set_status(f"ERROR: {exc}")
            return

        if self._group_stack is not None:
            try:
                self._group_stack.clear()
            except Exception:
                pass

        self._active_groups.clear()
        self._group_models.clear()
        self._group_shapes.clear()

        if self._plan_provider is None or not self._plan_provider.has_stage:
            self._set_status("No USD stage loaded")
            if self._scene_view is not None:
                try:
                    self._scene_view.scene.clear()
                except Exception:
                    pass
            return

        group_info = self._plan_provider.get_groups()
        if not group_info:
            self._set_status("Stage loaded but no minimap items were found")
            if self._scene_view is not None:
                try:
                    self._scene_view.scene.clear()
                except Exception:
                    pass
            return

        self._group_colors = {
            name: _PALETTE[i % len(_PALETTE)]
            for i, (name, _) in enumerate(sorted(group_info, key=lambda x: x[0].lower()))
        }

        with self._group_stack:
            for group_name, count in group_info:
                with ui.HStack(height=20):
                    model = ui.SimpleBoolModel()
                    model.set_value(True)
                    self._active_groups.add(group_name)

                    ui.CheckBox(model=model, width=20)
                    model.add_value_changed_fn(
                        lambda m, gn=group_name: self._on_group_toggled(gn, m.get_value_as_bool())
                    )
                    ui.Label(f"{group_name} ({count})", height=20)
                    self._group_models[group_name] = model

        self._set_status(
            f"Loaded {sum(c for _, c in group_info)} items across {len(group_info)} groups "
            f"(up axis: {self._plan_provider.up_axis})"
        )
        self._needs_view_update = True

    def _on_group_toggled(self, group_name: str, enabled: bool):
        if enabled:
            self._active_groups.add(group_name)
            self._rebuild_scene(self._last_cam_pos)
        else:
            self._active_groups.discard(group_name)
            for shape in self._group_shapes.pop(group_name, []):
                try:
                    shape.visible = False
                except Exception:
                    pass
        self._needs_view_update = True

    def _rebuild_scene(self, cam_pos=None):
        if self._plan_provider is None or self._scene_view is None:
            return

        if self._full_view or cam_pos is None:
            bx0 = by0 = bx1 = by1 = None
        else:
            cx, cy = self._plan_provider.world_to_plan(cam_pos)
            buf = self._view_size_m
            wa = self._widget_aspect()
            bx0 = cx - buf * wa
            bx1 = cx + buf * wa
            by0 = cy - buf
            by1 = cy + buf

        active_rects = self._plan_provider.get_rects(
            self._active_groups,
            bx0, by0, bx1, by1,
        )

        self._scene_view.scene.clear()
        self._group_shapes = {}
        self._root_tf = None
        self._cam_xf = None

        with self._scene_view.scene:
            self._root_tf = sc.Transform(transform=sc.Matrix44(1.0))
            with self._root_tf:
                for group_name in sorted(self._active_groups):
                    color = self._group_colors.get(group_name, _PALETTE[0])
                    items = active_rects.get(group_name, [])
                    shapes = self._build_group_shapes(items, color, True)
                    self._group_shapes[group_name] = shapes

            self._cam_xf = sc.Transform(
                transform=sc.Matrix44(
                    1.0, 0.0, 0.0, 0.0,
                    0.0, 1.0, 0.0, 0.0,
                    0.0, 0.0, 1.0, 0.0,
                    0.0, 0.0, 0.1, 1.0,
                )
            )
            with self._cam_xf:
                self._build_indicator()

        self._update_view_transform(cam_pos)

    def _build_group_shapes(self, items: list, color: list, visible: bool) -> list:
        shapes = []
        for item in items:
            min_x, min_y, max_x, max_y = item.rect_xy
            pts3d = [
                [min_x, min_y, 0.0],
                [max_x, min_y, 0.0],
                [max_x, max_y, 0.0],
                [min_x, max_y, 0.0],
                [min_x, min_y, 0.0],
            ]

            try:
                shape = sc.Curve(
                    pts3d,
                    thicknesses=[1.0],
                    colors=[color],
                    curve_type=sc.Curve.CurveType.LINEAR,
                )
                shape.visible = visible
                shapes.append(shape)
            except Exception:
                for j in range(len(pts3d) - 1):
                    line = sc.Line(pts3d[j], pts3d[j + 1], color=color)
                    line.visible = visible
                    shapes.append(line)

        return shapes

    def _build_indicator(self):
        fov = _CAM_FOV_HALF
        fl = _CAM_FOV_LEN

        sc.Line(
            [0.0, 0.0, 0.0],
            [-math.sin(fov) * fl, math.cos(fov) * fl, 0.0],
            color=_CAM_FOV_COLOR,
        )
        sc.Line(
            [0.0, 0.0, 0.0],
            [math.sin(fov) * fl, math.cos(fov) * fl, 0.0],
            color=_CAM_FOV_COLOR,
        )
        sc.Curve(
            [
                [-math.sin(fov) * fl, math.cos(fov) * fl, 0.0],
                [0.0, fl, 0.0],
                [math.sin(fov) * fl, math.cos(fov) * fl, 0.0],
            ],
            thicknesses=[1.0],
            colors=[_CAM_FOV_COLOR],
            curve_type=sc.Curve.CurveType.LINEAR,
        )
        try:
            sc.Arc(_CAM_DOT_R, axis=2, color=_CAM_COLOR)
        except Exception:
            r = _CAM_DOT_R
            n = 12
            circ = [
                [r * math.cos(2 * math.pi * i / n), r * math.sin(2 * math.pi * i / n), 0.0]
                for i in range(n + 1)
            ]
            sc.Curve(
                circ,
                thicknesses=[2.0],
                colors=[_CAM_COLOR],
                curve_type=sc.Curve.CurveType.LINEAR,
            )

    def _update_view_transform(self, cam_pos=None):
        if self._root_tf is None or self._plan_provider is None:
            return

        fe = self._plan_provider.full_extent

        if self._full_view or cam_pos is None:
            pad = max(fe[2] - fe[0], fe[3] - fe[1], 1.0) * 0.05
            min_x = fe[0] - pad
            max_x = fe[2] + pad
            min_y = fe[1] - pad
            max_y = fe[3] + pad
            self._view_center_plan = ((min_x + max_x) / 2.0, (min_y + max_y) / 2.0)
        else:
            cx, cy = self._plan_provider.world_to_plan(cam_pos)
            r = self._view_size_m / 2.0

            widget_aspect = self._widget_aspect()
            min_x = cx - r * widget_aspect
            max_x = cx + r * widget_aspect
            min_y = cy - r
            max_y = cy + r
            self._view_center_plan = (cx, cy)

        scale_x, scale_y, tx, ty = _math.view_params(
            min_x, max_x, min_y, max_y,
            widget_aspect=self._widget_aspect(),
            margin=_SCENE_MARGIN,
        )

        self._scene_scale_x = scale_x
        self._scene_scale_y = scale_y
        self._scene_tx = tx
        self._scene_ty = ty

        self._root_tf.transform = _scale_translate_mat(scale_x, scale_y, tx, ty)
        self._needs_view_update = False

    def _widget_aspect(self) -> float:
        try:
            w = self._scene_view.computed_width
            h = self._scene_view.computed_height
            if w > 0 and h > 0:
                return w / h
        except Exception:
            pass
        return 2.0

    def _plan_to_ndc(self, x_m: float, y_m: float):
        return _math.enu_to_ndc(
            x_m, y_m,
            self._scene_scale_x, self._scene_scale_y,
            self._scene_tx, self._scene_ty,
        )

    def _start_tracking(self):
        self._update_sub = (
            omni.kit.app.get_app()
            .get_update_event_stream()
            .create_subscription_to_pop(self._on_update)
        )

    def _stop_tracking(self):
        self._update_sub = None

    def _on_update(self, _event):
        now = time.time()
        if now - self._last_update_time < MIN_UPDATE_INTERVAL:
            return
        self._last_update_time = now

        cam_pos, cam_fwd = self._get_camera_state()

        should_rebuild = self._needs_view_update
        if (
            not self._full_view
            and not self._needs_view_update
            and cam_pos is not None
            and self._view_center_plan is not None
            and self._plan_provider is not None
        ):
            cx, cy = self._plan_provider.world_to_plan(cam_pos)
            dx = cx - self._view_center_plan[0]
            dy = cy - self._view_center_plan[1]
            thr = self._view_size_m * BASE_RECENTER_FRAC
            if dx * dx + dy * dy > thr * thr:
                should_rebuild = True

        if should_rebuild:
            self._rebuild_scene(cam_pos)

        if cam_pos is None or self._cam_xf is None or self._plan_provider is None:
            return

        if self._last_cam_pos is not None and self._last_cam_fwd is not None:
            dx = cam_pos[0] - self._last_cam_pos[0]
            dy = cam_pos[1] - self._last_cam_pos[1]
            dz = cam_pos[2] - self._last_cam_pos[2]
            if dx * dx + dy * dy + dz * dz < POSITION_THRESHOLD_STAGE_UNITS ** 2:
                dot = (
                    cam_fwd[0] * self._last_cam_fwd[0]
                    + cam_fwd[1] * self._last_cam_fwd[1]
                    + cam_fwd[2] * self._last_cam_fwd[2]
                )
                if dot > HEADING_COS_THRESHOLD:
                    return

        self._last_cam_pos = cam_pos
        self._last_cam_fwd = cam_fwd
        self._update_indicator(cam_pos, cam_fwd)

    def _update_indicator(self, cam_pos, cam_fwd):
        if self._cam_xf is None or self._plan_provider is None:
            return

        plan_x, plan_y = self._plan_provider.world_to_plan(cam_pos)
        ndc_x, ndc_y = self._plan_to_ndc(plan_x, plan_y)

        fwd_u, fwd_v = self._plan_provider.world_vec_to_plan(cam_fwd)
        heading = math.atan2(fwd_u, fwd_v)
        c, s = math.cos(heading), math.sin(heading)

        self._cam_xf.transform = _rotation_translate_mat(c, s, ndc_x, ndc_y)

    def _get_camera_state(self):
        try:
            from omni.kit.viewport.utility import get_active_viewport
            from pxr import Usd, UsdGeom
            import omni.usd

            viewport = get_active_viewport()
            if viewport is None:
                return None, None

            stage = omni.usd.get_context().get_stage()
            if stage is None:
                return None, None

            cam_prim = stage.GetPrimAtPath(viewport.camera_path)
            if not cam_prim or not cam_prim.IsValid():
                return None, None

            xformable = UsdGeom.Xformable(cam_prim)
            xform = xformable.ComputeLocalToWorldTransform(Usd.TimeCode.Default())
            pos = xform.ExtractTranslation()
            z_row = xform.GetRow(2)
            forward = (-z_row[0], -z_row[1], -z_row[2])
            return (pos[0], pos[1], pos[2]), forward
        except Exception:
            return None, None

    def _set_status(self, text: str):
        if self._status_label is not None:
            self._status_label.text = text
