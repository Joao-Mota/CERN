import omni.ext
import omni.usd
import omni.kit.app
import carb.settings

from . import api as ops_api

SETTINGS_PREFIX = "/omni/cern/ops"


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

        # If a stage is already open (file was open before extension loaded),
        # the OPENED event already fired — handle catalog now.
        try:
            stage = omni.usd.get_context().get_stage()
            if stage is not None:
                st = ops_api.get_catalog_status()
                if st.get("loaded"):
                    print("[omni.cern.ops] Stage already open: catalog found, loading...")
                    ops_api.refresh_catalog_state(emit_event=True)
                else:
                    print("[omni.cern.ops] Stage already open: no catalog found, building...")
                    ops_api.rebuild_catalog_for_stage()
                    ops_api.refresh_catalog_state(emit_event=True)
        except Exception as e:
            print(f"[omni.cern.ops] startup catalog check failed: {e}")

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
        t = getattr(event, "type", None)
        t_val = int(t) if t is not None else -1

        # OPENED: clear cache and set flag to build once assets are loaded
        if self._is_event(event, "OPENED") or t_val == 6:
            ops_api.clear_catalog_cache()
            if bool(s.get(f"{SETTINGS_PREFIX}/catalog/enabled")):
                self._pending_catalog_build = True
            else:
                ops_api.refresh_catalog_state(emit_event=True)
            return

        # Assets loaded (type 12): now the stage is fully populated, safe to build
        if t_val == 12 and getattr(self, "_pending_catalog_build", False):
            self._pending_catalog_build = False
            if bool(s.get(f"{SETTINGS_PREFIX}/catalog/rebuild_on_stage_open")):
                try:
                    st = ops_api.get_catalog_status()
                    if st.get("loaded"):
                        print("[omni.cern.ops] Stage loaded: catalog already exists, loading...")
                    else:
                        print("[omni.cern.ops] Stage loaded: no catalog found, building...")
                        ops_api.rebuild_catalog_for_stage()
                    ops_api.refresh_catalog_state(emit_event=True)
                except Exception as e:
                    print(f"[omni.cern.ops] catalog build failed: {e}")
            return

        elif self._is_event(event, "CLOSED") or t_val == 5:
            ops_api.clear_catalog_cache()
            try:
                ops_api.refresh_catalog_state(emit_event=True)
            except Exception:
                pass
