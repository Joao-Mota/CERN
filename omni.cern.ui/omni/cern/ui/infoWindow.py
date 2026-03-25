import omni.ui as ui
import omni.usd
import omni.kit.app
from pxr import Sdf
from omni.cern.ops import api as ops_api


class InfoWindow:
    def __init__(self, title="CERN Info"):
        self._title = title
        self._window = ui.Window(title, width=520, height=760)

        self._selected_prim_path = None
        self._context_assembly_path = None
        self._next_assembly_path = None
        self._selected_item = None
        self._assembly_item = None

        self._catalog_cache = None
        self._catalog_by_path = {}

        self._update_sub = omni.kit.app.get_app().get_update_event_stream().create_subscription_to_pop(
            self._on_update,
            name="omni.cern.ui.info_window.update",
        )

        with self._window.frame:
            with ui.VStack(spacing=4):
                ui.Separator(height=4)

                self._scroll = ui.ScrollingFrame(
                    horizontal_scrollbar_policy=ui.ScrollBarPolicy.SCROLLBAR_ALWAYS_OFF,
                    vertical_scrollbar_policy=ui.ScrollBarPolicy.SCROLLBAR_AS_NEEDED,
                )
                with self._scroll:
                    self._content = ui.VStack(spacing=6)

        self.refresh(force=True)

    def destroy(self):
        try:
            self._update_sub = None
        except Exception:
            pass

        try:
            if self._window:
                self._window.destroy()
        except Exception:
            pass

    def _on_update(self, _event):
        self.refresh()

    def refresh(self, force=False):
        selected_path = self._get_selected_prim_path()

        if not force and selected_path == self._selected_prim_path:
            return

        self._ensure_catalog_cache()

        if not selected_path:
            self._selected_prim_path = None
            self._context_assembly_path = None
            self._next_assembly_path = None
            self._selected_item = None
            self._assembly_item = None
            self._rebuild_content()
            return

        self._selected_prim_path = selected_path
        self._context_assembly_path = self._find_promoted_selection_path(selected_path)
        self._next_assembly_path = self._find_parent_assembly_path(
            self._context_assembly_path or selected_path
        )

        self._selected_item, _ = self._find_item_for_selected_path(selected_path)

        if self._context_assembly_path:
            self._assembly_item, _ = self._find_item_for_selected_path(self._context_assembly_path)
        else:
            self._assembly_item = None

        self._rebuild_content()

    def _get_selected_prim_path(self):
        ctx = omni.usd.get_context()
        if ctx is None:
            return None

        selection = ctx.get_selection()
        if selection is None:
            return None

        paths = selection.get_selected_prim_paths()
        if not paths:
            return None

        return paths[0]

    def _set_selection(self, prim_path):
        ctx = omni.usd.get_context()
        if ctx is None:
            return

        selection = ctx.get_selection()
        if selection is None:
            return

        selection.set_selected_prim_paths([prim_path], True)

    def _ensure_catalog_cache(self):
        try:
            catalog = ops_api.load_catalog_for_stage()
        except Exception:
            catalog = None

        if not catalog:
            self._catalog_cache = None
            self._catalog_by_path = {}
            return

        if catalog is self._catalog_cache:
            return

        self._catalog_cache = catalog
        self._catalog_by_path = {
            item.get("prim_path"): item
            for item in catalog.get("items", [])
            if item.get("prim_path")
        }

    def _find_item_for_selected_path(self, prim_path):
        if not prim_path or not self._catalog_by_path:
            return None, None

        item = self._catalog_by_path.get(prim_path)
        if item:
            return item, prim_path

        current = Sdf.Path(prim_path)
        while current and not current.IsAbsoluteRootPath():
            current = current.GetParentPath()
            if not current or current.IsAbsoluteRootPath():
                break

            candidate = current.pathString
            item = self._catalog_by_path.get(candidate)
            if item:
                return item, candidate

        return None, None

    def _find_promoted_selection_path(self, prim_path):
        if not prim_path or not self._catalog_by_path:
            return prim_path

        current = Sdf.Path(prim_path)
        nearest_catalogued = None

        while current and not current.IsAbsoluteRootPath():
            candidate = current.pathString
            item = self._catalog_by_path.get(candidate)

            if item:
                if nearest_catalogued is None:
                    nearest_catalogued = candidate

                item_type = str(item.get("type") or "").lower()
                if "assembly" in item_type:
                    return candidate

            current = current.GetParentPath()
            if not current or current.IsAbsoluteRootPath():
                break

        return nearest_catalogued or prim_path

    def _find_parent_assembly_path(self, prim_path):
        if not prim_path or not self._catalog_by_path:
            return None

        current = Sdf.Path(prim_path).GetParentPath()

        while current and not current.IsAbsoluteRootPath():
            candidate = current.pathString
            item = self._catalog_by_path.get(candidate)

            if item:
                item_type = str(item.get("type") or "").lower()
                if "assembly" in item_type:
                    return candidate

            current = current.GetParentPath()
            if not current or current.IsAbsoluteRootPath():
                break

        return None

    def _has_any_value(self, item, keys):
        if not item:
            return False
        for key in keys:
            value = item.get(key)
            if value is not None and str(value).strip() != "":
                return True
        return False

    def _rebuild_content(self):
        self._content.clear()

        with self._content:
            if not self._selected_prim_path:
                ui.Label("Select an object in the viewport or from the controls window.", word_wrap=True)
                return

            assembly_text = "Assembly: —"
            if self._assembly_item:
                assembly_def = self._assembly_item.get("definition") or "Unknown"
                assembly_doc = self._assembly_item.get("document_number") or "No document number"
                assembly_text = f"Assembly: {assembly_def} ({assembly_doc})"

            ui.Label(assembly_text, height=24, style={"color": 0xFFCCCCCC})

            if self._next_assembly_path:
                ui.Button(
                    "Select Parent Assembly",
                    height=28,
                    clicked_fn=lambda p=self._next_assembly_path: self._set_selection(p),
                )

            item = self._selected_item
            if not item:
                ui.Spacer(height=6)
                ui.Label("No catalog entry matched this selection.", word_wrap=True)
                return

            self._add_section("PLM")
            self._add_row("Type", item.get("type"))
            self._add_row("Document Number", item.get("document_number"))
            self._add_row("Version", item.get("version"))
            self._add_row("Definition", item.get("definition"))
            self._add_row("Drawing Reference", item.get("cern_drawing_reference"))
            self._add_row("State", item.get("state"))
            self._add_row("Material", item.get("material"))
            self._add_row("PLM ID", item.get("plm_id"))

            layout_keys = ["element_anchor","element_dcum_start","element_dcum_end","element_description","element_layout_name","element_layout_type_name","element_machine","layout_anchor","layout_dcum_valid_from_day","layout_dcum_valid_from_tag",
                "layout_dcum_expiry_day","layout_dcum_expiry_tag","layout_description","layout_detail","layout_detail_description","layout_detail_id","layout_detail_text","layout_doc_number","layout_doc_ref_id","layout_doc_revision","layout_id",
                "layout_name","layout_type_id","layout_type_name","layout_machine","layout_model_transform_description","layout_model_transform_id","layout_model_transform_name",]

            if self._has_any_value(item, layout_keys):
                self._add_section("Layout")
                self._add_row("Element Anchor", item.get("element_anchor"))
                self._add_row("Element DCUM Start", item.get("element_dcum_start"))
                self._add_row("Element DCUM End", item.get("element_dcum_end"))
                self._add_row("Element Description", item.get("element_description"))
                self._add_row("Element Layout Name", item.get("element_layout_name"))
                self._add_row("Element Layout Type", item.get("element_layout_type_name"))
                self._add_row("Element Machine", item.get("element_machine"))

                self._add_row("Layout Anchor", item.get("layout_anchor"))
                self._add_row("Layout Valid From Day", item.get("layout_dcum_valid_from_day"))
                self._add_row("Layout Valid From Tag", item.get("layout_dcum_valid_from_tag"))
                self._add_row("Layout Expiry Day", item.get("layout_dcum_expiry_day"))
                self._add_row("Layout Expiry Tag", item.get("layout_dcum_expiry_tag"))
                self._add_row("Layout Description", item.get("layout_description"))
                self._add_row("Layout Detail", item.get("layout_detail"))
                self._add_row("Layout Detail Description", item.get("layout_detail_description"))
                self._add_row("Layout Detail ID", item.get("layout_detail_id"))
                self._add_row("Layout Detail Text", item.get("layout_detail_text"))
                self._add_row("Layout Doc Number", item.get("layout_doc_number"))
                self._add_row("Layout Doc Ref ID", item.get("layout_doc_ref_id"))
                self._add_row("Layout Doc Revision", item.get("layout_doc_revision"))
                self._add_row("Layout ID", item.get("layout_id"))
                self._add_row("Layout Name", item.get("layout_name"))
                self._add_row("Layout Type ID", item.get("layout_type_id"))
                self._add_row("Layout Type Name", item.get("layout_type_name"))
                self._add_row("Layout Machine", item.get("layout_machine"))
                self._add_row("Model Transform Description", item.get("layout_model_transform_description"))
                self._add_row("Model Transform ID", item.get("layout_model_transform_id"))
                self._add_row("Model Transform Name", item.get("layout_model_transform_name"))

            element_layout_name = item.get("element_layout_name")
            tasks = ops_api.get_tasks_for_layout_name(element_layout_name)
            stats = ops_api.get_task_csv_data_stats()
            self._add_row("Task CSV Ready", str(stats.get("ready")))
            self._add_row("Tasks Total", str(stats.get("tasks_total")))

            self._add_section("Task CSV Debug")
            self._add_row("Selected Layout Name", element_layout_name)
            self._add_row("Matched Tasks", str(len(tasks)))

            for i, task in enumerate(tasks[:5], start=1):
                self._add_row(f"Task {i} Name", task.get("NAME"))
                self._add_row(f"Task {i} ID", task.get("ID"))
                self._add_row(f"Task {i} Matched Layout", task.get("_matched_layout_name"))
                self._add_row(f"Task {i} Location", task.get("_matched_location_name"))
                self._add_row(f"Task {i} Source", task.get("_match_source"))
                ui.Spacer(height=4)

    def _add_section(self, title):
        ui.Spacer(height=6)
        ui.Label(title, height=20, style={"color": 0xFFAAAAAA})

    def _add_row(self, label, value):
        if value is None or str(value).strip() == "":
            return
        with ui.HStack(height=24, spacing=8):
            ui.Label(f"{label}:", width=150, style={"color": 0xFF888888})
            field = ui.StringField(height=22)
            field.model.set_value(str(value))
