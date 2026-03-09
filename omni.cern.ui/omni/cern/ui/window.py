import omni.ui as ui
import omni.usd

from omni.cern.ops import api as ops_api
from omni.cern.ops import state as ops_state

_MAX_RESULTS = 50


class CatalogWindow:
    def __init__(self, title="Catalog"):
        self._results = []
        self._catalog = None
        self._worksets = []
        self._selected_workset_id = None

        self._window = ui.Window(title, width=520, height=760, dockPreference=ui.DockPreference.LEFT)
        with self._window.frame:
            with ui.VStack(spacing=8, height=0):
                self._status_label = ui.Label("", height=18)
                self._counts_label = ui.Label("", height=18)

                ui.Separator()
                self._build_controls()

                ui.Separator()
                self._build_active_view_block()

                ui.Separator()
                self._build_workset_block()

                ui.Separator()
                self._results_label = ui.Label("Results: 0", height=18)
                self._results_stack = ui.VStack(spacing=4, height=0)

        ops_state.subscribe(self._on_ops_event)

        self._stage_sub = omni.usd.get_context().get_stage_event_stream().create_subscription_to_pop(
            self._on_stage_event, name="omni.cern.ui.stage_listener"
        )

        self._refresh_status()
        self._refresh_active_view_ui()
        self._refresh_undo_redo_ui()
        self._refresh_worksets()

    def destroy(self):
        ops_state.unsubscribe(self._on_ops_event)
        self._stage_sub = None
        self._window = None

    def _build_controls(self):
        # Agent mode
        with ui.HStack(spacing=6, height=24):
            ui.Label("Agent:", width=50)

            initial_idx = 1 if ops_state.get_assistant_mode() else 0
            self._agent_mode_combo = ui.ComboBox(initial_idx, "Bounded", "Assistant", width=140)

            model = self._agent_mode_combo.model
            idx_model = model.get_item_value_model(None, 0)
            idx_model.add_value_changed_fn(self._on_agent_mode_changed)

        # Search mode + query
        with ui.HStack(spacing=6, height=24):
            ui.Label("Mode:", width=50)
            self._mode_combo = ui.ComboBox(0, "design_id", "instance_id", "occurrence_id", width=140)
            self._query_field = ui.StringField(width=220)
            self._query_field.model.set_value("")

        # Search controls
        with ui.HStack(spacing=6, height=28):
            ui.Button("Rebuild Catalog", clicked_fn=self._on_rebuild)
            ui.Button("Reload Catalog", clicked_fn=self._on_reload)
            ui.Button("Search", clicked_fn=self._on_search)
            ui.Button("Select All", clicked_fn=self._on_select_all)
            ui.Button("Clear Selection", clicked_fn=self._on_clear_selection)

        # Result actions
        with ui.HStack(spacing=6, height=28):
            ui.Button("Ghost Others", clicked_fn=self._on_ghost_results)
            ui.Button("Show Only", clicked_fn=self._on_show_only_results)
            ui.Button("Save Current", clicked_fn=self._on_save_current_workset)

    def _build_active_view_block(self):
        self._active_mode_label = ui.Label("View: None", height=18)
        self._active_counts_label = ui.Label("Focus: 0 | Affected: 0", height=18)
        self._active_source_label = ui.Label("Source: -", height=18)

        with ui.HStack(spacing=6, height=28):
            self._undo_btn = ui.Button("Undo", clicked_fn=self._on_undo)
            self._redo_btn = ui.Button("Redo", clicked_fn=self._on_redo)
            self._reset_view_btn = ui.Button("Reset View", clicked_fn=self._on_reset_view)

    def _build_workset_block(self):
        ui.Label("Worksets", height=18)

        with ui.HStack(spacing=6, height=24):
            ui.Label("Name:", width=50)
            self._workset_name_field = ui.StringField(width=250)
            self._workset_name_field.model.set_value("")

        with ui.HStack(spacing=6, height=24):
            ui.Label("Desc:", width=50)
            self._workset_desc_field = ui.StringField(width=250)
            self._workset_desc_field.model.set_value("")

        with ui.HStack(spacing=6, height=28):
            ui.Button("Refresh", clicked_fn=self._refresh_worksets)
            ui.Button("Save Current", clicked_fn=self._on_save_current_workset)
            ui.Button("Load", clicked_fn=self._on_load_selected_workset)
            ui.Button("Delete", clicked_fn=self._on_delete_selected_workset)

        self._worksets_label = ui.Label("Saved: 0", height=18)
        self._worksets_stack = ui.VStack(spacing=4, height=140)

    # -------------------------
    # Events
    # -------------------------

    def _on_ops_event(self, event_name: str, payload: dict):
        if event_name == ops_state.CATALOG_STATUS_CHANGED:
            self._refresh_status()

        elif event_name == getattr(ops_state, "ASSISTANT_MODE_CHANGED", "cern.assistant_mode.changed"):
            enabled = bool(payload.get("enabled"))
            try:
                idx_model = self._agent_mode_combo.model.get_item_value_model(None, 0)
                idx_model.set_value(1 if enabled else 0)
            except Exception:
                pass

        elif event_name == getattr(ops_state, "VIEW_STATE_CHANGED", "view_state_changed"):
            self._refresh_active_view_ui()

        elif event_name == getattr(ops_state, "UNDO_REDO_CHANGED", "undo_redo_changed"):
            self._refresh_undo_redo_ui()

        elif event_name == getattr(ops_state, "WORKSETS_CHANGED", "worksets_changed"):
            self._refresh_worksets_ui_from_state()

        elif event_name == getattr(ops_state, "WORKSET_CHANGED", "workset_changed"):
            self._refresh_worksets_ui_from_state()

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
        if self._is_event(event, "CLOSED"):
            self._catalog = None
            self._set_results([])
            self._status_label.text = "No stage loaded."
            self._counts_label.text = "items=? | design_ids=? | instance_ids=? | occurrence_ids=?"
            self._active_mode_label.text = "View: None"
            self._active_counts_label.text = "Focus: 0 | Affected: 0"
            self._active_source_label.text = "Source: -"
            self._worksets_label.text = "Saved: 0"
            self._worksets_stack.clear()

    # -------------------------
    # Helpers
    # -------------------------

    def _get_mode(self) -> str:
        modes = ["design_id", "instance_id", "occurrence_id"]
        idx = 0
        try:
            m = self._mode_combo.model
            idx_model = m.get_item_value_model(None, 0)
            idx = int(idx_model.get_value_as_int())
        except Exception:
            idx = 0
        return modes[idx] if 0 <= idx < len(modes) else "design_id"

    def _get_query_text(self) -> str:
        try:
            return self._query_field.model.get_value_as_string().strip()
        except Exception:
            return ""

    def _result_paths(self):
        return [r.get("prim_path") for r in self._results if r.get("prim_path")]

    def _set_info_status(self, text: str):
        self._status_label.text = text

    # -------------------------
    # Catalog callbacks
    # -------------------------

    def _on_rebuild(self):
        try:
            ops_api.rebuild_catalog_for_stage()
            ops_api.refresh_catalog_state(emit_event=True)
            self._refresh_worksets()
        except Exception as e:
            self._set_info_status(f"Catalog rebuild failed: {e}")

    def _on_reload(self):
        try:
            ops_api.clear_catalog_cache()
            ops_api.refresh_catalog_state(emit_event=True)
            self._refresh_worksets()
        except Exception as e:
            self._set_info_status(f"Catalog reload failed: {e}")

    def _on_search(self):
        self._catalog = ops_api.load_catalog_for_stage()
        if not self._catalog:
            self._status_label.text = "Catalog not loaded (missing/stale). Rebuild first."
            self._set_results([])
            return

        text = self._get_query_text()
        if not text:
            self._set_results([])
            return

        mode = self._get_mode()
        index = self._catalog.get("index", {})
        items = self._catalog.get("items", [])

        if mode == "design_id":
            idxs = index.get("by_design_id", {}).get(text, [])
        elif mode == "instance_id":
            idxs = index.get("by_instance_id", {}).get(text, [])
        else:
            idxs = index.get("by_occurrence_id", {}).get(text, [])

        res = [items[i] for i in idxs[:_MAX_RESULTS]]
        self._set_results(res, total=len(idxs))

    def _on_select_all(self):
        if not self._results:
            return
        paths = self._result_paths()
        self._select_paths(paths)

    def _on_clear_selection(self):
        ctx = omni.usd.get_context()
        sel = ctx.get_selection()
        sel.set_selected_prim_paths([], True)

    # -------------------------
    # Scene action callbacks
    # -------------------------

    def _on_ghost_results(self):
        paths = self._result_paths()
        if not paths:
            self._set_info_status("No results to ghost/focus.")
            return

        query = self._get_query_text() or None
        result = ops_api.ghost_except(
            keep_paths=paths,
            root_path="/Root/World",
            source_query=query,
        )
        if not result.get("ok"):
            self._set_info_status(f"Ghost Others failed: {result.get('error', 'unknown_error')}")
        else:
            self._set_info_status(
                f"Ghost Others applied to {len(result.get('affected_paths', []))} focus paths."
            )

    def _on_show_only_results(self):
        paths = self._result_paths()
        if not paths:
            self._set_info_status("No results to isolate/show.")
            return

        query = self._get_query_text() or None
        result = ops_api.hide_except(
            keep_paths=paths,
            root_path="/Root/World",
            source_query=query,
        )
        if not result.get("ok"):
            self._set_info_status(f"Show Only failed: {result.get('error', 'unknown_error')}")
        else:
            self._set_info_status(
                f"Show Only applied to {len(result.get('affected_paths', []))} focus paths."
            )

    def _on_undo(self):
        result = ops_api.scene_undo()
        if not result.get("ok"):
            self._set_info_status(f"Undo failed: {result.get('error', 'nothing_to_undo')}")
        else:
            self._set_info_status(f"Undid: {result.get('label', result.get('action', 'operation'))}")

    def _on_redo(self):
        result = ops_api.scene_redo()
        if not result.get("ok"):
            self._set_info_status(f"Redo failed: {result.get('error', 'nothing_to_redo')}")
        else:
            self._set_info_status(f"Redid: {result.get('label', result.get('action', 'operation'))}")

    def _on_reset_view(self):
        result = ops_api.reset_view()
        if not result.get("ok"):
            self._set_info_status(f"Reset View failed: {result.get('error', 'unknown_error')}")
        else:
            self._set_info_status("View reset to baseline.")

    # -------------------------
    # Workset callbacks
    # -------------------------

    def _refresh_worksets(self):
        result = ops_api.list_worksets()
        if not result.get("ok"):
            self._worksets = []
            self._refresh_worksets_ui_from_state()
            return
        self._worksets = result.get("worksets", [])
        self._refresh_worksets_ui_from_state()

    def _on_save_current_workset(self):
        name = ""
        desc = ""
        try:
            name = self._workset_name_field.model.get_value_as_string().strip()
        except Exception:
            pass
        try:
            desc = self._workset_desc_field.model.get_value_as_string().strip()
        except Exception:
            pass

        if not name:
            query = self._get_query_text()
            if query:
                name = query
            else:
                name = "Saved Workset"

        result = ops_api.save_workset(name=name, description=desc, source_query=self._get_query_text() or None)
        if not result.get("ok"):
            self._set_info_status(f"Save Current failed: {result.get('error', 'unknown_error')}")
            return

        ws = result.get("workset", {})
        self._selected_workset_id = ws.get("id")
        self._set_info_status(f"Saved workset: {ws.get('name', 'Unnamed')}")
        self._refresh_worksets()

    def _on_load_selected_workset(self):
        if not self._selected_workset_id:
            self._set_info_status("No workset selected.")
            return

        result = ops_api.load_workset(self._selected_workset_id)
        if not result.get("ok"):
            self._set_info_status(f"Load failed: {result.get('error', 'unknown_error')}")
            return

        ws = result.get("workset", {})
        self._set_info_status(f"Loaded workset: {ws.get('name', 'Unnamed')}")

    def _on_delete_selected_workset(self):
        if not self._selected_workset_id:
            self._set_info_status("No workset selected.")
            return

        result = ops_api.delete_workset(self._selected_workset_id)
        if not result.get("ok"):
            self._set_info_status(f"Delete failed: {result.get('error', 'unknown_error')}")
            return

        deleted_id = self._selected_workset_id
        self._selected_workset_id = None
        self._set_info_status(f"Deleted workset: {deleted_id}")
        self._refresh_worksets()

    # -------------------------
    # UI update
    # -------------------------

    def _refresh_status(self):
        st = ops_api.get_catalog_status()
        reason = st.get("reason")
        path = st.get("path", "")
        self._status_label.text = f"Catalog status: {reason} | path={path}"

        self._catalog = ops_api.load_catalog_for_stage()
        if self._catalog:
            idx = self._catalog.get("index", {})
            items = self._catalog.get("items", [])
            self._counts_label.text = (
                f"items={len(items)} | design_ids={len(idx.get('by_design_id', {}))} | "
                f"instance_ids={len(idx.get('by_instance_id', {}))} | "
                f"occurrence_ids={len(idx.get('by_occurrence_id', {}))}"
            )
        else:
            self._counts_label.text = "items=? | design_ids=? | instance_ids=? | occurrence_ids=?"

    def _refresh_active_view_ui(self):
        st = ops_state.get_state()
        av = getattr(st, "active_view", None)

        if not av or av.mode == "none":
            self._active_mode_label.text = "View: None"
            self._active_counts_label.text = "Focus: 0 | Affected: 0"
            self._active_source_label.text = "Source: -"
            return

        pretty_mode = {
            "ghost_except": "Ghost Others",
            "hide_except": "Show Only",
        }.get(av.mode, av.mode)

        focus_count = len(av.focus_paths or [])
        affected_count = len(av.affected_paths or [])
        source = av.source_query or "-"

        self._active_mode_label.text = f"View: {pretty_mode}"
        self._active_counts_label.text = f"Focus: {focus_count} | Affected: {affected_count}"
        self._active_source_label.text = f"Source: {source}"

    def _refresh_undo_redo_ui(self):
        st = ops_state.get_state()
        undo_count = len(getattr(st, "undo_stack", []) or [])
        redo_count = len(getattr(st, "redo_stack", []) or [])

        try:
            self._undo_btn.enabled = undo_count > 0
        except Exception:
            pass
        try:
            self._redo_btn.enabled = redo_count > 0
        except Exception:
            pass

    def _refresh_worksets_ui_from_state(self):
        st = ops_state.get_state()
        self._worksets = list(getattr(st, "worksets", []) or [])
        active_ws = getattr(st, "active_workset", None)
        if active_ws and active_ws.get("id"):
            self._selected_workset_id = active_ws.get("id")

        self._worksets_label.text = f"Saved: {len(self._worksets)}"

        self._worksets_stack.clear()
        with self._worksets_stack:
            if not self._worksets:
                ui.Label("No saved worksets.", height=18)
            else:
                for ws in self._worksets:
                    ws_id = ws.get("id", "")
                    ws_name = ws.get("name", "Unnamed")
                    ws_mode = ws.get("mode", "none")
                    focus_count = len(ws.get("focus_paths", []) or [])

                    selected = ws_id == self._selected_workset_id
                    prefix = "• " if selected else ""

                    with ui.HStack(spacing=4, height=44):
                        ui.Button(
                            f"{prefix}{ws_name}\n{ws_mode} | focus={focus_count}",
                            clicked_fn=lambda w=ws: self._select_workset_row(w),
                        )

    def _set_results(self, results, total=None):
        self._results = results
        total = len(results) if total is None else total
        self._results_label.text = f"Results: {total} (showing {len(results)})"

        self._results_stack.clear()
        with self._results_stack:
            for r in results:
                disp = r.get("display_name") or "(no display)"
                p = r.get("prim_path") or ""
                row_text = f"{disp}\n{p}"
                ui.Button(
                    row_text,
                    height=44,
                    clicked_fn=lambda rr=r: self._select_paths([rr["prim_path"]]),
                )

    def _select_paths(self, paths):
        ctx = omni.usd.get_context()
        sel = ctx.get_selection()
        sel.set_selected_prim_paths(paths, True)

    def _select_workset_row(self, workset: dict):
        self._selected_workset_id = workset.get("id")
        try:
            self._workset_name_field.model.set_value(workset.get("name", ""))
        except Exception:
            pass
        try:
            self._workset_desc_field.model.set_value(workset.get("description", ""))
        except Exception:
            pass
        self._refresh_worksets_ui_from_state()

    def set_visible(self, v: bool):
        self._window.visible = bool(v)

    def _on_agent_mode_changed(self, model):
        try:
            idx = int(model.get_value_as_int())
        except Exception:
            idx = 0

        # 0 = Bounded, 1 = Assistant
        ops_state.set_assistant_mode(idx == 1, emit_event=True)
