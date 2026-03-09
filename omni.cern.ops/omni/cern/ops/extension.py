import omni.ext
import omni.usd
import carb.settings

from . import api as ops_api

SETTINGS_PREFIX = "/omni/cern/ops"


class OmniCernOpsExtension(omni.ext.IExt):
    def on_startup(self, ext_id: str):
        s = carb.settings.get_settings()

        s.set_default(f"{SETTINGS_PREFIX}/catalog/enabled", True)
        s.set_default(f"{SETTINGS_PREFIX}/catalog/build_mode", "loaded_only")
        s.set_default(f"{SETTINGS_PREFIX}/catalog/index_xforms_only", True)
        s.set_default(f"{SETTINGS_PREFIX}/catalog/dir_mode", "next_to_stage")
        s.set_default(f"{SETTINGS_PREFIX}/catalog/dir_fallback", "${app_data}/cern/catalogs")
        s.set_default(f"{SETTINGS_PREFIX}/catalog/rebuild_on_stage_open", True)

        self._stage_sub = omni.usd.get_context().get_stage_event_stream().create_subscription_to_pop(
            self._on_stage_event, name="omni.cern.ops.stage_listener"
        )

        try:
            ops_api.refresh_catalog_state(emit_event=True)
        except Exception:
            pass

        print("[omni.cern.ops] started")

    def on_shutdown(self):
        self._stage_sub = None
        print("[omni.cern.ops] shutdown")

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

        if self._is_event(event, "OPENED"):
            if not bool(s.get(f"{SETTINGS_PREFIX}/catalog/enabled")):
                ops_api.clear_catalog_cache()
                ops_api.refresh_catalog_state(emit_event=True)
                return

            ops_api.clear_catalog_cache()

            if bool(s.get(f"{SETTINGS_PREFIX}/catalog/rebuild_on_stage_open")):
                try:
                    print("[omni.cern.ops] Stage opened: rebuilding catalog...")
                    ops_api.rebuild_catalog_for_stage()
                except Exception as e:
                    print(f"[omni.cern.ops] rebuild on stage open failed: {e}")

            try:
                ops_api.refresh_catalog_state(emit_event=True)
            except Exception as e:
                print(f"[omni.cern.ops] refresh_catalog_state error: {e}")

        elif self._is_event(event, "CLOSED"):
            ops_api.clear_catalog_cache()
            try:
                ops_api.refresh_catalog_state(emit_event=True)
            except Exception:
                pass
