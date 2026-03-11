import omni.ui as ui
import omni.usd
import omni.kit.app
from pathlib import Path

_ICONS_DIR = str(Path(__file__).parent / "icons")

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
            self._window.frame.set_style({"Window": {"padding": 6}})
            with ui.VStack(spacing=8, height=0):
                with ui.HStack(spacing=6, height=18):
                    self._status_dot = ui.Label("", width=14, height=18)
                    self._status_label = ui.Label("", height=18, width=ui.Fraction(1))
                    self._counts_label = ui.Label("", height=18, width=ui.Fraction(2), style={"color": 0xFF888888})

                ui.Separator()
                ui.Spacer(height=2)
                self._build_active_view_block()
                ui.Spacer(height=2)

                ui.Separator()
                self._build_workset_block()
                ui.Spacer(height=2)

                ui.Separator()
                self._build_controls()

                self._results_header = ui.HStack(spacing=6, height=18, visible=False)
                with self._results_header:
                    ui.Label("RESULTS", height=18, style={"color": 0xFF999999, "font_size": 11})
                    self._results_label = ui.Label("0", height=18, style={"color": 0xFF888888})
                self._results_scroll = ui.ScrollingFrame(
                    height=200,
                    visible=False,
                    horizontal_scrollbar_policy=ui.ScrollBarPolicy.SCROLLBAR_ALWAYS_OFF,
                    vertical_scrollbar_policy=ui.ScrollBarPolicy.SCROLLBAR_AS_NEEDED,
                )
                with self._results_scroll:
                    self._results_stack = ui.VStack(spacing=2, width=ui.Fraction(1))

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
        ui.Label("SEARCH", height=18, alignment=ui.Alignment.CENTER, style={"color": 0xFF999999, "font_size": 13})

        # Search row
        with ui.HStack(spacing=6, height=28):
            self._query_field = ui.StringField()
            self._query_field.model.set_value("")
            ui.Button("Search", width=60, clicked_fn=self._on_search)

        # Result actions
        with ui.HStack(spacing=6, height=28):
            ui.Button("Select All", clicked_fn=self._on_select_all)
            ui.Button("Clear", width=60, clicked_fn=self._on_clear_selection)
            ui.Button("Ghost Others", clicked_fn=self._on_ghost_results)
            ui.Button("Show Only", clicked_fn=self._on_show_only_results)



    def _build_active_view_block(self):

        with ui.HStack(spacing=6, height=28):
            self._undo_btn = ui.Button("", width=36, height=28, image_url=f"{_ICONS_DIR}/undo.svg", image_width=20, image_height=20, clicked_fn=self._on_undo, tooltip="Undo last view change")
            self._redo_btn = ui.Button("", width=36, height=28, image_url=f"{_ICONS_DIR}/redo.svg", image_width=20, image_height=20, clicked_fn=self._on_redo, tooltip="Redo last view change")
            self._reset_view_btn = ui.Button("Reset View", width=100, clicked_fn=self._on_reset_view)
            ui.Label("Fly-to:", width=40, style={"color": 0xFF888888})
            self._cam_anim_enabled = ops_api.get_camera_anim_enabled()
            self._cam_anim_btn = ui.Button(
                "ON" if self._cam_anim_enabled else "OFF",
                width=46,
                height=22,
                tooltip="Toggle smooth camera animation",
                clicked_fn=self._on_cam_anim_toggle,
                style={
                    "background_color": 0xFF4CAF50 if self._cam_anim_enabled else 0xFF555555,
                    "color": 0xFFFFFFFF,
                    "border_radius": 11,
                    "font_size": 11,
                },
            )

    def _build_workset_block(self):
        ui.Label("WORKSETS", height=18, alignment=ui.Alignment.CENTER, style={"color": 0xFF999999, "font_size": 13})

        with ui.HStack(spacing=6, height=28):
            self._workset_name_field = ui.StringField()
            self._workset_name_field.model.set_value("")
            ui.Button("Save", width=50, clicked_fn=self._on_save_current_workset)

        self._worksets_stack = ui.VStack(spacing=4, height=0)

    # -------------------------
    # Events
    # -------------------------

    def _on_ops_event(self, event_name: str, payload: dict):
        if event_name == ops_state.CATALOG_STATUS_CHANGED:
            self._refresh_status()


        elif event_name == getattr(ops_state, "VIEW_STATE_CHANGED", "view_state_changed"):
            self._refresh_active_view_ui()

        elif event_name == getattr(ops_state, "UNDO_REDO_CHANGED", "undo_redo_changed"):
            self._refresh_undo_redo_ui()
            self._defer_refresh_worksets()

        elif event_name == getattr(ops_state, "WORKSETS_CHANGED", "worksets_changed"):
            self._defer_refresh_worksets()

        elif event_name == getattr(ops_state, "WORKSET_CHANGED", "workset_changed"):
            self._defer_refresh_worksets()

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
        if self._is_event(event, "OPENED"):
            self._status_dot.text = "*"
            self._status_label.text = "Building catalog..."
            self._counts_label.text = ""
            import asyncio
            async def _auto_build():
                await omni.kit.app.get_app().next_update_async()
                try:
                    st = ops_api.get_catalog_status()
                    if not st.get("loaded"):
                        ops_api.rebuild_catalog_for_stage()
                    ops_api.refresh_catalog_state(emit_event=True)
                    self._refresh_worksets()
                    self._refresh_status()
                except Exception as e:
                    self._status_dot.text = "!"
                    self._status_label.text = f"Catalog build failed: {e}"
            asyncio.ensure_future(_auto_build())

        elif self._is_event(event, "CLOSED"):
            self._catalog = None
            self._set_results([])
            self._status_dot.text = "o"
            self._status_label.text = "No stage loaded"
            self._counts_label.text = ""

            self._worksets_stack.clear()

    # -------------------------
    # Helpers
    # -------------------------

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

        index = self._catalog.get("index", {})
        items = self._catalog.get("items", [])

        # Search across all indexes, deduplicate preserving order
        seen = set()
        idxs = []
        for key in ["by_design_id", "by_instance_id", "by_occurrence_id"]:
            for i in index.get(key, {}).get(text, []):
                if i not in seen:
                    seen.add(i)
                    idxs.append(i)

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

    def _on_cam_anim_changed(self, model):
        ops_api.set_camera_anim_enabled(model.get_value_as_bool())

    def _on_cam_anim_toggle(self):
        self._cam_anim_enabled = not self._cam_anim_enabled
        ops_api.set_camera_anim_enabled(self._cam_anim_enabled)
        self._cam_anim_btn.text = "ON" if self._cam_anim_enabled else "OFF"
        self._cam_anim_btn.set_style({
            "background_color": 0xFF4CAF50 if self._cam_anim_enabled else 0xFF555555,
            "color": 0xFFFFFFFF,
            "border_radius": 11,
            "font_size": 11,
        })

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
        try:
            name = self._workset_name_field.model.get_value_as_string().strip()
        except Exception:
            pass
        if not name:
            query = self._get_query_text()
            if query:
                name = query
            else:
                name = "Saved Workset"

        result = ops_api.save_workset(name=name, description="", source_query=self._get_query_text() or None)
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
        self._on_delete_workset(self._selected_workset_id)

    def _on_delete_workset(self, workset_id: str):
        result = ops_api.delete_workset(workset_id)
        if not result.get("ok"):
            self._set_info_status(f"Delete failed: {result.get('error', 'unknown_error')}")
            return
        if self._selected_workset_id == workset_id:
            self._selected_workset_id = None
        self._set_info_status(f"Deleted workset.")
        self._refresh_worksets()

    # -------------------------
    # UI update
    # -------------------------

    def _refresh_status(self):
        st = ops_api.get_catalog_status()
        reason = st.get("reason", "")
        loaded = st.get("loaded", False)

        if reason == "no_stage":
            self._status_dot.text = "o"
            self._status_label.text = "No stage loaded"
            self._counts_label.text = ""
        elif loaded:
            self._status_dot.text = "*"
            self._status_label.text = "Catalog ready"
        else:
            self._status_dot.text = "!"
            friendly = {"missing": "Catalog not built yet", "error": "Catalog error"}.get(reason, reason)
            self._status_label.text = friendly

        self._catalog = ops_api.load_catalog_for_stage()
        if self._catalog:
            idx = self._catalog.get("index", {})
            items = self._catalog.get("items", [])
            n_design = len(idx.get("by_design_id", {}))
            n_inst = len(idx.get("by_instance_id", {}))
            n_occ = len(idx.get("by_occurrence_id", {}))
            self._counts_label.text = f"{len(items)} items  ·  {n_design} design  ·  {n_inst} instance  ·  {n_occ} occurrence"
        else:
            self._counts_label.text = ""

    def _refresh_active_view_ui(self):
        pass  # active view labels removed — undo/redo buttons handle state feedback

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
        active_id = active_ws.get("id") if active_ws else None
        self._selected_workset_id = active_id

        self._worksets_stack.clear()
        with self._worksets_stack:
            if not self._worksets:
                ui.Label("No saved worksets.", height=18, style={"color": 0xFF888888})
            else:
                for ws in self._worksets:
                    ws_id = ws.get("id", "")
                    ws_name = ws.get("name", "Unnamed")
                    is_active = ws_id == active_id

                    with ui.HStack(spacing=4, height=28):
                        ui.Button(
                            ws_name,
                            enabled=not is_active,
                            style={"color": 0xFF888888} if is_active else {},
                            clicked_fn=lambda w=ws: self._select_workset_row(w),
                        )
                        ui.Button(
                            "",
                            width=28,
                            image_url=f"{_ICONS_DIR}/trash.svg",
                            image_width=16,
                            image_height=16,
                            tooltip="Delete workset",
                            clicked_fn=lambda wid=ws_id: self._on_delete_workset(wid),
                        )

    def _set_results(self, results, total=None):
        self._results = results
        total = len(results) if total is None else total
        has_results = total > 0

        self._results_header.visible = has_results
        self._results_scroll.visible = has_results
        self._results_label.text = f"{total} (showing {len(results)})" if total != len(results) else str(total)

        self._results_stack.clear()
        with self._results_stack:
            for r in results:
                disp = r.get("display_name") or "(no name)"
                design_id = r.get("design_id") or ""
                row_text = f"{disp}" if not design_id else f"{disp}  —  {design_id}"
                ui.Button(
                    row_text,
                    height=28,
                    clicked_fn=lambda rr=r: self._select_paths([rr["prim_path"]]),
                )

    def _select_paths(self, paths):
        ctx = omni.usd.get_context()
        sel = ctx.get_selection()
        sel.set_selected_prim_paths(paths, True)

    def _defer_refresh_worksets(self):
        """Schedule a workset UI refresh for the next frame, safe to call from event callbacks."""
        import asyncio
        async def _deferred():
            await omni.kit.app.get_app().next_update_async()
            self._refresh_worksets_ui_from_state()
        asyncio.ensure_future(_deferred())

    def _select_workset_row(self, workset: dict):

        self._selected_workset_id = workset.get("id")
        try:
            self._workset_name_field.model.set_value(workset.get("name", ""))
        except Exception:
            pass
        # Load the workset into the scene.
        workset_id = workset.get("id")
        if workset_id:
            try:
                ops_api.load_workset(workset_id)
            except Exception as e:
                print(f"[CERNWindow] workset load error: {e}")
        self._defer_refresh_worksets()

    def set_visible(self, v: bool):
        self._window.visible = bool(v)
