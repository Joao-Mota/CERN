import asyncio

import omni.ext
import omni.usd
import omni.kit.app
import carb.settings
from pxr import UsdGeom, Usd, Sdf
from omni.kit.viewport.utility import get_active_viewport
from omni.cern.ops import api as ops_api

SETTINGS_PREFIX = "/omni/cern/ops"

# Hardcoded camera settings
CAMERA_PATH = "/OmniverseKit_Persp"
CAMERA_FOCAL_LENGTH = 8.0


class OmniCernOpsExtension(omni.ext.IExt):
    def on_startup(self, ext_id: str):
        self._pending_catalog_build = False
        s = carb.settings.get_settings()

        s.set_default(f"{SETTINGS_PREFIX}/catalog/enabled", True)
        s.set_default(f"{SETTINGS_PREFIX}/catalog/build_mode", "loaded_only")
        s.set_default(f"{SETTINGS_PREFIX}/catalog/index_xforms_only", True)
        s.set_default(f"{SETTINGS_PREFIX}/catalog/dir_mode", "next_to_stage")
        s.set_default(f"{SETTINGS_PREFIX}/catalog/dir_fallback", "${app_data}/cern/catalogs")
        s.set_default(f"{SETTINGS_PREFIX}/catalog/rebuild_on_stage_open", True)

        task_source = (
            s.get("/exts/omni.cern.ops/task/source")
            or s.get("/exts/omni.cern.ops/task_csv/task_path")
        )

        if task_source:
            try:
                ops_api.load_task_data(task_source)
                print("[omni.cern.ops] Task data loaded")
                print("[omni.cern.ops] Stats:", ops_api.get_task_data_stats())
            except Exception as e:
                print(f"[omni.cern.ops] Failed to load task data: {e}")

        try:
            self._stage_sub = omni.usd.get_context().get_stage_event_stream().create_subscription_to_pop(
                self._on_stage_event, name="omni.cern.ops.stage_listener"
            )
        except Exception as e:
            print(f"[omni.cern.ops] failed to subscribe to stage events: {e}")
            self._stage_sub = None

        try:
            ops_api.refresh_catalog_state(emit_event=True)
        except Exception:
            pass

        try:
            stage = omni.usd.get_context().get_stage()
            if stage is not None:
                self._apply_camera_focal_length(stage)
                asyncio.ensure_future(self._apply_camera_focal_length_next_frame())

                st = ops_api.get_catalog_status()
                if st.get("loaded"):
                    print("[omni.cern.ops] Stage already open: catalog found, loading...")
                    ops_api.refresh_catalog_state(emit_event=True)
                    try:
                        ops_api.rebuild_task_matches_for_stage()
                        print("[omni.cern.ops] Task matches rebuilt for current stage")
                        print("[omni.cern.ops] Stats:", ops_api.get_task_data_stats())
                    except Exception as e:
                        print(f"[omni.cern.ops] task match rebuild failed: {e}")
                else:
                    print("[omni.cern.ops] Stage already open: no catalog found, building...")
                    ops_api.rebuild_catalog_for_stage()
                    ops_api.refresh_catalog_state(emit_event=True)
                    try:
                        ops_api.rebuild_task_matches_for_stage()
                        print("[omni.cern.ops] Task matches rebuilt for current stage")
                        print("[omni.cern.ops] Stats:", ops_api.get_task_data_stats())
                    except Exception as e:
                        print(f"[omni.cern.ops] task match rebuild failed: {e}")
        except Exception as e:
            print(f"[omni.cern.ops] startup catalog check failed: {e}")

    def on_shutdown(self):
        self._stage_sub = None

        try:
            ops_api.clear_task_data()
        except Exception:
            pass

    async def _apply_camera_focal_length_next_frame(self):
        try:
            await omni.kit.app.get_app().next_update_async()
            stage = omni.usd.get_context().get_stage()
            if stage is not None:
                self._apply_camera_focal_length(stage)
        except Exception as e:
            print(f"[omni.cern.ops] Failed to apply camera focal length next frame: {e}")

    def _apply_camera_focal_length(self, stage):
        try:
            camera_path = Sdf.Path(CAMERA_PATH)
            focal_length = float(CAMERA_FOCAL_LENGTH)

            viewport = get_active_viewport()
            if viewport:
                try:
                    viewport.camera_path = str(camera_path)
                except Exception as e:
                    print(f"[omni.cern.ops] Failed to set viewport camera path: {e}")

            cam = UsdGeom.Camera.Get(stage, camera_path)
            if not cam or not cam.GetPrim().IsValid():
                print(f"[omni.cern.ops] Camera not found at path: {camera_path}")
                return

            session = stage.GetSessionLayer()
            with Usd.EditContext(stage, session):
                cam.GetFocalLengthAttr().Set(focal_length)

            print(
                f"[omni.cern.ops] Set camera focal length to "
                f"{cam.GetFocalLengthAttr().Get()} for {camera_path}"
            )

        except Exception as e:
            print(f"[omni.cern.ops] Failed to set camera focal length: {e}")

    def _is_event(self, event, name: str) -> bool:
        t = getattr(event, "type", None)
        if t is None:
            return False

        try:
            enum = getattr(omni.usd, "StageEventType", None)
            if enum is not None and hasattr(enum, name):
                return t == getattr(enum, name)
        except Exception:
            pass

        try:
            return getattr(t, "name", "") == name
        except Exception:
            return False

    def _on_stage_event(self, event):
        s = carb.settings.get_settings()
        t = getattr(event, "type", None)
        t_val = int(t) if t is not None else -1

        if self._is_event(event, "OPENED") or t_val == 6:
            ops_api.clear_catalog_cache()
            if bool(s.get(f"{SETTINGS_PREFIX}/catalog/enabled")):
                self._pending_catalog_build = True
            else:
                ops_api.refresh_catalog_state(emit_event=True)
            return

        if t_val == 12 and getattr(self, "_pending_catalog_build", False):
            self._pending_catalog_build = False

            try:
                stage = omni.usd.get_context().get_stage()
                if stage is not None:
                    self._apply_camera_focal_length(stage)
                    asyncio.ensure_future(self._apply_camera_focal_length_next_frame())
            except Exception as e:
                print(f"[omni.cern.ops] failed to apply camera focal length after load: {e}")

            if bool(s.get(f"{SETTINGS_PREFIX}/catalog/rebuild_on_stage_open")):
                try:
                    st = ops_api.get_catalog_status()
                    if st.get("loaded"):
                        print("[omni.cern.ops] Stage loaded: catalog already exists, loading...")
                    else:
                        ops_api.rebuild_catalog_for_stage()
                    ops_api.refresh_catalog_state(emit_event=True)

                    ops_api.rebuild_task_matches_for_stage()
                    print("[omni.cern.ops] Task matches rebuilt after stage load")
                    print("[omni.cern.ops] Stats:", ops_api.get_task_data_stats())

                except Exception as e:
                    print(f"[omni.cern.ops] catalog/task rebuild failed: {e}")

        elif self._is_event(event, "CLOSED") or t_val == 5:
            ops_api.clear_catalog_cache()
            try:
                ops_api.refresh_catalog_state(emit_event=True)
            except Exception:
                pass
