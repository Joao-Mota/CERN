import omni.ui as ui
import omni.usd
import omni.kit.app

from pxr import Sdf

from omni.cern.ops.api import CernOpsAPI


class InfoWindow:
    def __init__(self, title="CERN Info"):
        self._title = title
        self._ops = CernOpsAPI()

        self._window = ui.Window(title, width=520, height=760)
        self._selected_prim_path = None
        self._matched_catalog_path = None
        self._selected_item = None
        self._catalog_cache = None
        self._catalog_by_path = {}

        self._update_sub = omni.kit.app.get_app().get_update_event_stream().create_subscription_to_pop(
            self._on_update,
            name="omni.cern.ui.info_window.update",
        )

        with self._window.frame:
            self._root = ui.VStack(spacing=8)

            with self._root:
                self._status_label = ui.Label("No selection", height=22)

                ui.Separator()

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

        self._selected_prim_path = selected_path
        self._selected_item = None
        self._matched_catalog_path = None

        if not self._selected_prim_path:
            self._status_label.text = "No selection"
            self._rebuild_content()
            return

        self._ensure_catalog_cache()
        self._selected_item, self._matched_catalog_path = self._find_item_for_selected_path(self._selected_prim_path)

        if self._selected_item:
            if self._matched_catalog_path == self._selected_prim_path:
                self._status_label.text = f"Selected: {self._selected_prim_path}"
            else:
                self._status_label.text = f"Selected: {self._selected_prim_path}  →  matched: {self._matched_catalog_path}"
        else:
            self._status_label.text = f"Selected: {self._selected_prim_path} (not found in catalog)"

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

    def _ensure_catalog_cache(self):
        try:
            catalog = self._ops.load_catalog_for_stage()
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

        # Exact match first
        item = self._catalog_by_path.get(prim_path)
        if item:
            return item, prim_path

        # Then walk up ancestors until we find an indexed xform/catalog item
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

    def _rebuild_content(self):
        self._content.clear()

        with self._content:
            if not self._selected_prim_path:
                ui.Label("Select an object in the viewport or from the controls window.", word_wrap=True)
                return

            item = self._selected_item
            if not item:
                self._add_section("Selection")
                self._add_row("Selected Prim", self._selected_prim_path)
                ui.Spacer(height=6)
                ui.Label(
                    "No catalog entry matched this prim directly. If your catalog indexes only Xforms, try selecting the parent assembly or rebuild the catalog.",
                    word_wrap=True,
                )
                return

            self._add_section("Selection")
            self._add_row("Selected Prim", self._selected_prim_path)
            self._add_row("Catalog Match", self._matched_catalog_path)

            self._add_section("Scene")
            self._add_row("Prim Path", item.get("prim_path"))
            self._add_row("Parent Path", item.get("parent_path"))
            self._add_row("Type", item.get("type"))
            self._add_row("Definition", item.get("definition"))

            self._add_section("PLM")
            self._add_row("Document Number", item.get("document_number"))
            self._add_row("Version", item.get("version"))
            self._add_row("Drawing Reference", item.get("cern_drawing_reference"))
            self._add_row("State", item.get("state"))
            self._add_row("Material", item.get("material"))
            self._add_row("PLM ID", item.get("plm_id"))

            tokens = item.get("tokens")
            if tokens:
                self._add_section("Tokens")
                self._add_multiline_value(", ".join(tokens))

    def _add_section(self, title):
        ui.Spacer(height=6)
        ui.Label(title, height=20, style={"color": 0xFFAAAAAA})

    def _add_row(self, label, value):
        value = "" if value is None else str(value)
        with ui.HStack(height=24, spacing=8):
            ui.Label(f"{label}:", width=150, style={"color": 0xFF888888})
            field = ui.StringField(height=22)
            field.model.set_value(value)

    def _add_multiline_value(self, value):
        value = "" if value is None else str(value)
        field = ui.StringField(height=22)
        field.model.set_value(value)
