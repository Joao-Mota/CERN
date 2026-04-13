import asyncio
from pathlib import Path

import omni.kit.app
import omni.ui as ui
import omni.usd

from omni.cern.ops import api as ops_api
from omni.cern.ops import state as ops_state


_ICONS_DIR = str(Path(__file__).parent / "icons")


class ControlsWindow:
    def __init__(self, title="Controls"):
        self._results = []
        self._worksets = []
        self._selected_result_path = None

        self._window = ui.Window(
            title,
            width=520,
            height=760,
            dockPreference=ui.DockPreference.LEFT,
        )

        with self._window.frame:
            self._window.frame.set_style({"Window": {"padding": 6}})

            with ui.VStack(spacing=8, height=0):
                with ui.HStack(spacing=6, height=18):
                    self._status_dot = ui.Label("", width=14, height=18)
                    self._status_label = ui.Label("", height=18, width=ui.Fraction(1))
                    self._counts_label = ui.Label(
                        "",
                        height=18,
                        width=ui.Fraction(2),
                        style={"color": 0xFF888888},
                    )

                ui.Separator()
                ui.Spacer(height=2)
                self.build_controls_block()
                ui.Spacer(height=2)

                ui.Separator()
                self.build_workset_block()
                ui.Spacer(height=2)

                ui.Separator()
                self.build_search_block()
                ui.Spacer(height=2)

                self._results_header = ui.HStack(spacing=6, height=18, visible=False)
                with self._results_header:
                    ui.Label("RESULTS", height=18, style={"color": 0xFF999999, "font_size": 11})
                    self._results_label = ui.Label("0", height=18, style={"color": 0xFF888888})

                self._results_container = ui.Frame(height=260, visible=False)

                with self._results_container:
                    self._results_scroll = ui.ScrollingFrame(
                        height=ui.Fraction(1),
                        horizontal_scrollbar_policy=ui.ScrollBarPolicy.SCROLLBAR_ALWAYS_OFF,
                        vertical_scrollbar_policy=ui.ScrollBarPolicy.SCROLLBAR_AS_NEEDED,
                    )
                    with self._results_scroll:
                        self._results_stack = ui.VStack(spacing=2, width=ui.Fraction(1))

        ops_state.subscribe(self.on_ops_event)

        self._stage_sub = omni.usd.get_context().get_stage_event_stream().create_subscription_to_pop(
            self.on_stage_event,
            name="omni.cern.ui.stage_listener",
        )

        self.refresh_status()
        self.refresh_undo_redo_ui()
        self.refresh_worksets()

    def destroy(self):
        ops_state.unsubscribe(self.on_ops_event)
        self._stage_sub = None
        self._window = None

    # -------------------------------------------------------------------------
    # Build
    # -------------------------------------------------------------------------

    def build_controls_block(self):
        with ui.HStack(spacing=6, height=28):
            self._undo_btn = ui.Button(
                "",
                width=36,
                height=28,
                image_url=f"{_ICONS_DIR}/undo.svg",
                image_width=20,
                image_height=20,
                clicked_fn=self.on_undo,
                tooltip="Undo last view change",
            )
            self._redo_btn = ui.Button(
                "",
                width=36,
                height=28,
                image_url=f"{_ICONS_DIR}/redo.svg",
                image_width=20,
                image_height=20,
                clicked_fn=self.on_redo,
                tooltip="Redo last view change",
            )
            self._reset_view_btn = ui.Button("Reset View", width=100, clicked_fn=self.on_reset_view)

            ui.Label("Animation:", width=40, style={"color": 0xFF888888})

            self._cam_anim_enabled = ops_api.get_camera_animation_enabled()
            self._cam_anim_btn = ui.Button(
                "ON" if self._cam_anim_enabled else "OFF",
                width=46,
                height=22,
                tooltip="Toggle smooth camera animation",
                clicked_fn=self.on_cam_anim_toggle,
                style={
                    "background_color": 0xFF4CAF50 if self._cam_anim_enabled else 0xFF555555,
                    "color": 0xFFFFFFFF,
                    "border_radius": 11,
                    "font_size": 11,
                },
            )

    def build_workset_block(self):
        ui.Label(
            "WORKSETS",
            height=18,
            alignment=ui.Alignment.CENTER,
            style={"color": 0xFF999999, "font_size": 13},
        )

        with ui.HStack(spacing=6, height=28):
            self._workset_name_field = ui.StringField()
            self._workset_name_field.model.set_value("")
            ui.Button("Save", width=50, clicked_fn=self.on_save_current_workset)

        self._worksets_stack = ui.VStack(spacing=4, height=0)

    def build_search_block(self):
        ui.Label(
            "SEARCH",
            height=18,
            alignment=ui.Alignment.CENTER,
            style={"color": 0xFF999999, "font_size": 13},
        )

        with ui.HStack(spacing=6, height=28):
            self._query_field = ui.StringField()
            self._query_field.model.set_value("")
            self._query_field.model.add_end_edit_fn(lambda *_: self.on_search())
            ui.Button("Search", width=60, clicked_fn=self.on_search)

        with ui.HStack(spacing=6, height=28):
            ui.Button("Select All", clicked_fn=self.on_select_all)
            ui.Button("Clear", clicked_fn=self.on_clear_selection)
            ui.Button("Show Only", clicked_fn=self.on_show_only_results)

    # -------------------------------------------------------------------------
    # Event / status
    # -------------------------------------------------------------------------

    def on_ops_event(self, _event=None):
        self.refresh_undo_redo_ui()
        self.refresh_status()

    def on_stage_event(self, event):
        try:
            event_type = int(event.type)
        except Exception:
            return

        if event_type in (
            int(omni.usd.StageEventType.OPENED),
            int(omni.usd.StageEventType.CLOSED),
            int(omni.usd.StageEventType.SELECTION_CHANGED),
        ):
            self.refresh_status()
            self.refresh_undo_redo_ui()

    def refresh_status(self):
        catalog = ops_api.load_catalog_for_stage()

        if catalog:
            idx = catalog.get("index", {})
            items = catalog.get("items", [])
            n_docs = len(idx.get("by_document_number", {}))

            self._status_dot.text = "o"
            self._status_dot.set_style({"color": 0xFF4CAF50})
            self._status_label.text = "Catalog loaded"
            self._counts_label.text = f"{len(items)} items  ·  {n_docs} document numbers"
        else:
            self._status_dot.text = "o"
            self._status_dot.set_style({"color": 0xFF0000FF})
            self._status_label.text = "Catalog not loaded"
            self._counts_label.text = ""

    def refresh_undo_redo_ui(self):
        try:
            st = ops_state.get_state()
            can_undo = bool(getattr(st, "undo_stack", []))
            can_redo = bool(getattr(st, "redo_stack", []))
        except Exception:
            can_undo = False
            can_redo = False

        try:
            self._undo_btn.enabled = can_undo
            self._redo_btn.enabled = can_redo
        except Exception:
            pass

    # -------------------------------------------------------------------------
    # Helpers
    # -------------------------------------------------------------------------

    def get_query_text(self) -> str:
        try:
            return self._query_field.model.get_value_as_string().strip()
        except Exception:
            return ""

    def result_paths(self):
        paths = []
        seen = set()
        for row in self._results:
            row_paths = row.get("affected_paths") or []
            if not row_paths and row.get("prim_path"):
                row_paths = [row.get("prim_path")]
            for path in row_paths:
                if not path or path in seen:
                    continue
                seen.add(path)
                paths.append(path)
        return paths

    def set_info_status(self, text: str):
        self._status_label.text = text

    def select_paths(self, paths):
        ctx = omni.usd.get_context()
        ctx.get_selection().set_selected_prim_paths(paths, True)

    def defer_refresh_worksets(self):
        async def deferred():
            await omni.kit.app.get_app().next_update_async()
            self.refresh_worksets_ui_from_state()

        asyncio.ensure_future(deferred())

    def refresh_results_ui(self):
        async def deferred():
            await omni.kit.app.get_app().next_update_async()
            self.set_results(self._results, total=len(self._results))
        asyncio.ensure_future(deferred())

    # -------------------------------------------------------------------------
    # Search
    # -------------------------------------------------------------------------

    def on_search(self):
        text = self.get_query_text()
        if not text:
            self._selected_result_path = None
            self.set_results([])
            self._status_label.text = "Enter a search query."
            return

        result = ops_api.search_text(text)
        print("SEARCH RESULT:", result)
        if not result.get("ok"):
            self._selected_result_path = None
            self.set_results([])
            self._status_label.text = f"Search failed: {result.get('error', 'unknown_error')}"
            return

        results = result.get("results", [])
        total = result.get("count", len(results))
        self._selected_result_path = None
        self.set_results(results, total=total)

        classification = result.get("classification")
        if classification == "broad_actionable":
            self._status_label.text = result.get(
                "clarification_text",
                f"Found {total} result(s). This broad set is actionable.",
            )
        elif result.get("requires_clarification"):
            self._status_label.text = result.get(
                "clarification_text",
                "I’m not sure. Did you mean one of these results?",
            )
        elif results:
            self._status_label.text = f"Found {total} result(s)."
        else:
            suggestion = result.get("suggestion")       
            if suggestion:
                self._status_label.text = f'Did you mean "{suggestion}"?'
            else:
                self._status_label.text = "No results found."

    def set_results(self, results, total=None):
        self._results = results or []
        total = len(self._results) if total is None else total
        has_results = len(self._results) > 0

        self._results_header.visible = has_results
        self._results_container.visible = has_results
        self._results_label.text = str(total)

        self._results_stack.clear()
        with self._results_stack:
            for r in self._results:
                disp = r.get("definition") or r.get("type") or "(no name)"
                document_number = r.get("document_number") or ""
                row_text = f"{disp} - {document_number}" if document_number else disp
                prim_path = r.get("prim_path")
                is_selected_row = prim_path == self._selected_result_path

                with ui.HStack(spacing=4, height=30):
                    btn = ui.Button(
                        row_text,
                        width=ui.Fraction(1),
                        clicked_fn=lambda rr=r: self.on_select_result_row(rr),
                    )
                    btn.enabled = not is_selected_row

                    row_show_only = ui.Button(
                        "Show Only",
                        width=80,
                        clicked_fn=lambda rr=r: self.on_show_only_row(rr),
                    )
                    row_show_only.enabled = True

    def on_select_result_row(self, row):
        prim_path = row.get("prim_path")
        if not prim_path:
            self.set_info_status("No prim path for this result.")
            return

        self.select_paths([prim_path])
        self._selected_result_path = prim_path
        self.refresh_results_ui()
        self.set_info_status("Selected result.")

    def on_select_all(self):
        if self._results:
            self.select_paths(self.result_paths())
            self._selected_result_path = None
            self.refresh_results_ui()
            self.set_info_status(f"Selected {len(self._results)} result(s).")

    def on_clear_selection(self):
        omni.usd.get_context().get_selection().set_selected_prim_paths([], True)
        self._selected_result_path = None
        self.refresh_results_ui()
        self.set_info_status("Selection cleared.")

    def on_show_only_row(self, row):
        prim_path = row.get("prim_path")
        if not prim_path:
            self.set_info_status("No prim path for this result.")
            return

        result = ops_api.hide_except(
            keep_paths=[prim_path],
            root_path=None,
            source_query=self.get_query_text() or None,
        )

        if result.get("ok"):
            self._selected_result_path = prim_path
            self.refresh_results_ui()
            self.refresh_undo_redo_ui()
            self.set_info_status("Show Only applied.")
        else:
            self.set_info_status(f"Show Only failed: {result.get('error', 'unknown_error')}")

    def on_search(self):
        text = self.get_query_text()
        if not text:
            self._selected_result_path = None
            self.set_results([])
            self._status_label.text = "Enter a search query."
            return

        scene_result = ops_api.search_text(text)
        print("SEARCH RESULT:", scene_result)
        if not scene_result.get("ok"):
            self._selected_result_path = None
            self.set_results([])
            self._status_label.text = f"Search failed: {scene_result.get('error', 'unknown_error')}"
            return

        scene_rows = []
        for row in scene_result.get("results", []):
            scene_row = dict(row)
            prim_path = scene_row.get("prim_path")
            scene_row.setdefault("result_kind", "scene")
            scene_row.setdefault("affected_paths", [prim_path] if prim_path else [])
            scene_rows.append(scene_row)

        task_rows = []
        try:
            task_result = ops_api.task_search(text, limit=10)
        except Exception:
            task_result = {"ok": False, "tasks": []}

        if task_result.get("ok"):
            for task in task_result.get("tasks", []):
                task_id = (task.get("ID") or "").strip()
                if not task_id:
                    continue

                try:
                    resolved = ops_api.task_resolve_targets(task_id)
                except Exception:
                    resolved = {"ok": False, "affected_paths": []}

                affected_paths = resolved.get("affected_paths", [])
                if not affected_paths:
                    continue

                task_rows.append({
                    "result_kind": "task",
                    "task_id": task_id,
                    "task_name": (task.get("NAME") or "").strip(),
                    "task": task,
                    "prim_path": affected_paths[0],
                    "affected_paths": affected_paths,
                })

        results = scene_rows + task_rows
        total = len(results)
        self._selected_result_path = None
        self.set_results(results, total=total)

        classification = scene_result.get("classification")
        if classification == "broad_actionable":
            self._status_label.text = scene_result.get(
                "clarification_text",
                f"Found {total} result(s).",
            )
        elif scene_result.get("requires_clarification"):
            self._status_label.text = scene_result.get(
                "clarification_text",
                "I'm not sure. Did you mean one of these results?",
            )
        elif results:
            scene_count = len(scene_rows)
            task_count = len(task_rows)
            if scene_count and task_count:
                self._status_label.text = f"Found {scene_count} scene result(s) and {task_count} task result(s)."
            elif task_count:
                self._status_label.text = f"Found {task_count} task result(s)."
            else:
                self._status_label.text = f"Found {scene_count} scene result(s)."
        else:
            suggestion = scene_result.get("suggestion")
            if suggestion:
                self._status_label.text = f'Did you mean "{suggestion}"?'
            else:
                self._status_label.text = "No results found."

    def set_results(self, results, total=None):
        self._results = results or []
        total = len(self._results) if total is None else total
        has_results = len(self._results) > 0

        self._results_header.visible = has_results
        self._results_container.visible = has_results
        self._results_label.text = str(total)

        self._results_stack.clear()
        with self._results_stack:
            for r in self._results:
                if r.get("result_kind") == "task":
                    task_name = r.get("task_name") or "Unnamed task"
                    affected = len(r.get("affected_paths") or [])
                    suffix = f" ({affected} object{'s' if affected != 1 else ''})"
                    row_text = f"Task: {task_name}{suffix}"
                else:
                    disp = r.get("definition") or r.get("type") or "(no name)"
                    document_number = r.get("document_number") or ""
                    row_text = f"{disp} - {document_number}" if document_number else disp

                prim_path = r.get("prim_path")
                is_selected_row = prim_path == self._selected_result_path

                with ui.HStack(spacing=4, height=30):
                    btn = ui.Button(
                        row_text,
                        width=ui.Fraction(1),
                        clicked_fn=lambda rr=r: self.on_select_result_row(rr),
                    )
                    btn.enabled = not is_selected_row

                    row_show_only = ui.Button(
                        "Show Only",
                        width=80,
                        clicked_fn=lambda rr=r: self.on_show_only_row(rr),
                    )
                    row_show_only.enabled = True

    def on_select_result_row(self, row):
        paths = row.get("affected_paths") or []
        if not paths and row.get("prim_path"):
            paths = [row.get("prim_path")]
        if not paths:
            self.set_info_status("No prim path for this result.")
            return

        self.select_paths(paths)
        self._selected_result_path = paths[0]
        self.refresh_results_ui()
        if row.get("result_kind") == "task":
            self.set_info_status(f"Selected object(s) for task '{row.get('task_name') or row.get('task_id')}'.")
        else:
            self.set_info_status("Selected result.")

    def on_show_only_row(self, row):
        paths = row.get("affected_paths") or []
        if not paths and row.get("prim_path"):
            paths = [row.get("prim_path")]
        if not paths:
            self.set_info_status("No prim path for this result.")
            return

        result = ops_api.hide_except(
            keep_paths=paths,
            root_path=None,
            source_query=self.get_query_text() or None,
        )

        if result.get("ok"):
            self._selected_result_path = paths[0]
            self.refresh_results_ui()
            self.refresh_undo_redo_ui()
            if row.get("result_kind") == "task":
                self.set_info_status(f"Show Only applied to task '{row.get('task_name') or row.get('task_id')}'.")
            else:
                self.set_info_status("Show Only applied.")
        else:
            self.set_info_status(f"Show Only failed: {result.get('error', 'unknown_error')}")

    # -------------------------------------------------------------------------
    # Scene actions
    # -------------------------------------------------------------------------

    def on_show_only_results(self):
        paths = self.result_paths()
        if not paths:
            self.set_info_status("No results to isolate/show.")
            return

        result = ops_api.hide_except(
            keep_paths=paths,
            root_path=None,
            source_query=self.get_query_text() or None,
        )

        if result.get("ok"):
            self.refresh_undo_redo_ui()
            self.set_info_status(f"Show Only applied to {len(result.get('affected_paths', []))} object(s).")
        else:
            self.set_info_status(f"Show Only failed: {result.get('error', 'unknown_error')}")

    def on_undo(self):
        result = ops_api.scene_undo()
        if result.get("ok"):
            self.refresh_undo_redo_ui()
            self.set_info_status(f"Undid: {result.get('label', result.get('action', 'operation'))}")
        else:
            self.set_info_status(f"Undo failed: {result.get('error', 'nothing_to_undo')}")

    def on_redo(self):
        result = ops_api.scene_redo()
        if result.get("ok"):
            self.refresh_undo_redo_ui()
            self.set_info_status(f"Redid: {result.get('label', result.get('action', 'operation'))}")
        else:
            self.set_info_status(f"Redo failed: {result.get('error', 'nothing_to_redo')}")

    def on_reset_view(self):
        result = ops_api.reset_view()
        if result.get("ok"):
            self.refresh_undo_redo_ui()
            self.set_info_status("View reset to baseline.")
        else:
            self.set_info_status(f"Reset View failed: {result.get('error', 'unknown_error')}")

    def on_cam_anim_toggle(self):
        self._cam_anim_enabled = not self._cam_anim_enabled
        ops_api.set_camera_animation_enabled(self._cam_anim_enabled)
        self._cam_anim_btn.text = "ON" if self._cam_anim_enabled else "OFF"
        self._cam_anim_btn.set_style({
            "background_color": 0xFF4CAF50 if self._cam_anim_enabled else 0xFF0000FF,
            "color": 0xFFFFFFFF,
            "border_radius": 11,
            "font_size": 11,
        })

    # -------------------------------------------------------------------------
    # Worksets
    # -------------------------------------------------------------------------

    def refresh_worksets(self):
        result = ops_api.list_worksets()
        self._worksets = result.get("worksets", []) if result.get("ok") else []
        self.refresh_worksets_ui_from_state()

    def refresh_worksets_ui_from_state(self):
        self._worksets_stack.clear()

        with self._worksets_stack:
            if not self._worksets:
                ui.Label("No saved worksets.", style={"color": 0xFF888888})
                return

            for ws in self._worksets:
                name = ws.get("name", "Unnamed")
                workset_id = ws.get("id", "")

                with ui.HStack(spacing=4, height=28):
                    ui.Button(
                        name,
                        width=ui.Fraction(1),
                        clicked_fn=lambda wid=workset_id: self.on_load_workset(wid),
                    )
                    ui.Button(
                        "Delete",
                        width=60,
                        clicked_fn=lambda wid=workset_id: self.on_delete_workset(wid),
                    )

    def on_save_current_workset(self):
        name = ""
        try:
            name = self._workset_name_field.model.get_value_as_string().strip()
        except Exception:
            pass

        if not name:
            name = self.get_query_text() or "Saved Workset"

        result = ops_api.save_workset(
            name=name,
            description="",
            source_query=self.get_query_text() or None,
        )

        if result.get("ok"):
            self.set_info_status(f"Saved workset: {result.get('workset', {}).get('name', 'Unnamed')}")
            self.refresh_worksets()
        else:
            self.set_info_status(f"Save failed: {result.get('error', 'unknown_error')}")

    def on_load_workset(self, workset_id: str):
        result = ops_api.load_workset(workset_id)
        if result.get("ok"):
            self.set_info_status("Loaded workset.")
            self.defer_refresh_worksets()
            self.refresh_undo_redo_ui()
        else:
            self.set_info_status(f"Load failed: {result.get('error', 'unknown_error')}")

    def on_delete_workset(self, workset_id: str):
        result = ops_api.delete_workset(workset_id)
        if result.get("ok"):
            self.set_info_status("Deleted workset.")
            self.refresh_worksets()
        else:
            self.set_info_status(f"Delete failed: {result.get('error', 'unknown_error')}")
