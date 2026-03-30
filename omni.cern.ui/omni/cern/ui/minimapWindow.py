from __future__ import annotations

import logging
from typing import Optional

import omni.kit.app
import omni.ui as ui
import omni.ui.scene as sc
import math
import omni.usd
from omni.kit.widget.viewport import ViewportWidget
from omni.kit.viewport.utility import get_active_viewport
from pxr import Gf, Sdf, Usd, UsdGeom

logger = logging.getLogger(__name__)

MIN_UPDATE_INTERVAL = 0.05
ZOOM_LEVELS = [100000, 250000, 500000, 750000, 1000000]
DEFAULT_ZOOM_M = 250000


class MinimapWindow:
    def __init__(self, title="CERN Minimap"):
        self._window: Optional[ui.Window] = None
        self._title = title
        self._stage_event_sub = None

        self._viewport_widget: Optional[ViewportWidget] = None
        self._viewport_api = None

        # Keep a reference to the main viewport that existed when the minimap was created.
        # This avoids the minimap trying to follow itself after you click inside it.
        self._main_viewport_api = get_active_viewport()

        self._camera_path: Optional[str] = None
        self._camera_height: float = 10000.0

        self._view_size_m: float = DEFAULT_ZOOM_M
        self._zoom_label: Optional[ui.Label] = None
        self._status_label: Optional[ui.Label] = None

        self._update_sub = None
        self._last_update_time: float = 0.0
        self._last_main_cam_path: Optional[str] = None
        self._last_follow_xy: Optional[tuple[float, float]] = None

        self._overlay_view = None
        self._user_heading_xy = (1.0, 0.0)
        self._heading_angle_rad = 0.0

        self._build_ui()
        self._bind_viewport_api()
        self._ensure_minimap_camera()
        self._apply_zoom()
        self._start_tracking()

    def _build_ui(self):
        self._window = ui.Window(
            self._title,
            width=640,
            height=520,
        )

        with self._window.frame:
            with ui.VStack(spacing=6, content_clipping=True):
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
                    ui.Spacer()

                with ui.Frame(
                    height=ui.Fraction(1),
                    horizontal_clipping=True,
                    vertical_clipping=True,
                    separate_window=True,
                ):
                    with ui.ZStack(content_clipping=True, send_mouse_events_to_back=True):
                        self._viewport_widget = ViewportWidget(
                            usd_context_name="",
                            resolution="fill_frame",
                        )

                        with ui.Frame(width=ui.Fraction(1), height=ui.Fraction(1)):
                            with ui.Placer(
                                offset_x=ui.Percent(50),
                                offset_y=ui.Percent(50),
                                draggable=False,
                            ):
                                with ui.Frame(width=5, height=5):
                                    self._overlay_view = sc.SceneView()
                                    self._overlay_view.child_windows_input = False

                self._status_label = ui.Label("", height=18)

    def _bind_viewport_api(self):
        if self._viewport_widget is None:
            return
        self._viewport_api = self._viewport_widget.viewport_api

    def destroy(self):
        self._stop_tracking()

        if self._viewport_widget is not None:
            try:
                self._viewport_widget.destroy()
            except Exception:
                pass

        if self._window is not None:
            self._window.destroy()
            self._window = None

        self._viewport_widget = None
        self._viewport_api = None
        self._main_viewport_api = None
        self._stage_event_sub = None

    def _zoom_text(self) -> str:
        if self._view_size_m >= 1000:
            return f"{self._view_size_m / 1000:.1f} km"
        return f"{self._view_size_m:.0f} m"

    def _update_zoom_label(self):
        if self._zoom_label is not None:
            self._zoom_label.text = self._zoom_text()

    def _zoom_in(self):
        for level in reversed(ZOOM_LEVELS):
            if level < self._view_size_m:
                self._view_size_m = float(level)
                break
        self._update_zoom_label()
        self._apply_zoom()

    def _zoom_out(self):
        for level in ZOOM_LEVELS:
            if level > self._view_size_m:
                self._view_size_m = float(level)
                break
        self._update_zoom_label()
        self._apply_zoom()

    def _zoom_full(self):
        # For now, "Full" just uses the largest fixed level.
        # Later you can replace this with a real stage-bounds fit.
        self._view_size_m = float(ZOOM_LEVELS[-1])
        self._update_zoom_label()
        self._apply_zoom()

    def _set_status(self, text: str):
        if self._status_label is not None:
            self._status_label.text = text

    def _ensure_minimap_camera(self):
        if self._viewport_api is None:
            self._set_status("Viewport API not ready")
            return

        stage = omni.usd.get_context().get_stage()
        if stage is None:
            self._set_status("No USD stage loaded")
            return

        cam_path = Sdf.Path("/World/CERN_MinimapCamera")
        cam_prim = stage.GetPrimAtPath(cam_path)

        if not cam_prim or not cam_prim.IsValid():
            cam = UsdGeom.Camera.Define(stage, cam_path)
            cam_prim = cam.GetPrim()

            xform = UsdGeom.Xformable(cam_prim)
            xform.ClearXformOpOrder()
            translate_op = xform.AddTranslateOp()
            rotate_op = xform.AddRotateXYZOp()

            # Y-up top-down pose. If your stage is Z-up, adjust this rotation.
            translate_op.Set(Gf.Vec3d(0.0, 0.0, self._camera_height))
            rotate_op.Set(Gf.Vec3f(-90.0, 0.0, 180.0))

            cam.CreateProjectionAttr().Set(UsdGeom.Tokens.orthographic)
            cam.CreateClippingRangeAttr().Set(Gf.Vec2f(10000.0, 40000.0))

        self._camera_path = cam_path.pathString
        self._viewport_api.camera_path = self._camera_path
        self._set_status(f"Minimap camera: {self._camera_path}")

    def _get_minimap_camera_prim(self):
        if not self._camera_path:
            return None

        stage = omni.usd.get_context().get_stage()
        if stage is None:
            return None

        prim = stage.GetPrimAtPath(self._camera_path)
        if not prim or not prim.IsValid():
            return None
        return prim

    def _apply_zoom(self):
        prim = self._get_minimap_camera_prim()
        if prim is None:
            return

        cam = UsdGeom.Camera(prim)
        if not cam:
            return

        # For orthographic cameras, aperture controls the visible size.
        size = max(float(self._view_size_m) * 2.0, 1.0)
        cam.GetHorizontalApertureAttr().Set(size)
        cam.GetVerticalApertureAttr().Set(size)

        self._set_status(f"Map size: {self._zoom_text()}")

    def _start_tracking(self):
        if self._update_sub is not None:
            return
        app = omni.kit.app.get_app()
        stream = app.get_update_event_stream()
        self._update_sub = stream.create_subscription_to_pop(self._on_update, name="cern_minimap_follow")

    def _stop_tracking(self):
        if self._update_sub is not None:
            self._update_sub = None

    def _on_update(self, _event):
        now = omni.kit.app.get_app().get_time_since_start_ms() * 0.001
        if now - self._last_update_time < MIN_UPDATE_INTERVAL:
            return
        self._last_update_time = now
        self._sync_to_main_viewport()

    def _sync_to_main_viewport(self):
        if self._main_viewport_api is None:
            self._main_viewport_api = get_active_viewport()
            if self._main_viewport_api is None:
                return

        stage = omni.usd.get_context().get_stage()
        if stage is None:
            return

        main_cam_path = self._main_viewport_api.camera_path
        if not main_cam_path:
            return

        cam_prim = stage.GetPrimAtPath(main_cam_path)
        if not cam_prim or not cam_prim.IsValid():
            return

        xformable = UsdGeom.Xformable(cam_prim)
        world_xf = xformable.ComputeLocalToWorldTransform(Usd.TimeCode.Default())
        pos = world_xf.ExtractTranslation()

        # Camera looks down local -Z in USD
        forward = world_xf.TransformDir(Gf.Vec3d(0.0, 0.0, -1.0))

        follow_x = float(pos[0])
        follow_y = float(pos[1])

        heading_x = float(forward[0])
        heading_y = float(forward[1])

        # normalize heading in XY
        length = math.hypot(heading_x, heading_y)
        if length > 1e-6:
            heading_x /= length
            heading_y /= length
        else:
            heading_x, heading_y = 1.0, 0.0

        self._user_heading_xy = (heading_x, heading_y)
        self._heading_angle_rad = math.atan2(heading_y, heading_x)
        self._set_minimap_camera_center(follow_x, follow_y)
        self._rebuild_overlay()
        self._subscribe_stage_events()

    def _rebuild_overlay(self):
        if self._overlay_view is None:
            return

        try:
            self._overlay_view.scene.clear()

            # Inner arrow (white)
            arrow_inner = [
                (5.0,  0.0, 0.0),    # tip
                (-2.0,  2.0, 0.0),   # left shoulder
                (-0.8,  0.4, 0.0),   # left inner
                (-0.8, -0.4, 0.0),   # right inner
                (-2.0, -2.0, 0.0),   # right shoulder
            ]

            # Outer arrow (black outline), slightly larger
            arrow_outer = [
                (6.0,  0.0, 0.0),
                (-2.8,  2.8, 0.0),
                (-1.2,  0.6, 0.0),
                (-1.2, -0.6, 0.0),
                (-2.8, -2.8, 0.0),
            ]

            rot = sc.Matrix44.get_rotation_matrix(0.0, 0.0, self._heading_angle_rad)

            with self._overlay_view.scene:
                with sc.Transform(transform=rot):
                    # outline
                    sc.PolygonMesh(
                        arrow_outer,
                        [ui.color("#000000")] * 5,
                        [5],
                        [0, 1, 2, 3, 4],
                    )

                    sc.PolygonMesh(
                        arrow_inner,
                        [ui.color("#ffffff")] * 5,
                        [5],
                        [0, 1, 2, 3, 4],
                    )

        except Exception as e:
            self._set_status(f"Overlay error: {e}")

    def _set_minimap_camera_center(self, center_x: float, center_y: float):
        prim = self._get_minimap_camera_prim()
        if prim is None:
            return

        xform = UsdGeom.Xformable(prim)
        ops = xform.GetOrderedXformOps()

        translate_op = None
        rotate_op = None

        for op in ops:
            op_type = op.GetOpType()
            if op_type == UsdGeom.XformOp.TypeTranslate and translate_op is None:
                translate_op = op
            elif op_type == UsdGeom.XformOp.TypeRotateXYZ and rotate_op is None:
                rotate_op = op

        if translate_op is None or rotate_op is None:
            xform.ClearXformOpOrder()
            translate_op = xform.AddTranslateOp()
            rotate_op = xform.AddRotateXYZOp()

        translate_op.Set(Gf.Vec3d(center_x, center_y, self._camera_height))
        rotate_op.Set(Gf.Vec3f(0.0, 0.0, 0.0))

    def _subscribe_stage_events(self):
        if getattr(self, "_stage_events_sub", None) is not None:
            return

        usd_context = omni.usd.get_context()
        if not usd_context:
            return

        stream = usd_context.get_stage_event_stream()
        self._stage_events_sub = stream.create_subscription_to_pop(
            self._on_stage_event,
            name="cern_minimap_stage_events",
        )


    def _on_stage_event(self, event):
        try:
            event_type = int(event.type)
        except Exception:
            return

        # React when a stage is opened / becomes ready.
        # Depending on the build, OPENED is usually the important one.
        if event_type == int(omni.usd.StageEventType.OPENED):
            self._ensure_minimap_camera()
            self._apply_zoom()
            self._sync_to_main_viewport()
