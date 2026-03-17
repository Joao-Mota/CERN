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
                self._status_label = ui.Label("No selection", height=22)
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
            self._status_label.text = "No selection"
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

        if self._selected_item:
            self._status_label.text = "Object information"
        else:
            self._status_label.text = "Object information (selection not found in catalog)"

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

    def _add_section(self, title):
        ui.Spacer(height=6)
        ui.Label(title, height=20, style={"color": 0xFFAAAAAA})

    def _add_row(self, label, value):
        value = "" if value is None else str(value)
        with ui.HStack(height=24, spacing=8):
            ui.Label(f"{label}:", width=150, style={"color": 0xFF888888})
            field = ui.StringField(height=22)
            field.model.set_value(value)
