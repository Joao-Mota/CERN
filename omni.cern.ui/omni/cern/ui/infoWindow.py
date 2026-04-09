import omni.ui as ui
import omni.usd
import omni.kit.app
import carb
from pxr import Sdf
from omni.cern.ops import api as ops_api


def _prim_name(path: str) -> str:
    if not path:
        return ""
    return path.rsplit("/", 1)[-1]


# ---------------------------------------------------------------------------
# Task type → selection outline color mapping
# ---------------------------------------------------------------------------
# Colors are (R, G, B) floats in [0, 1].
# The task type is matched case-insensitively against WORKTYPE_PROJECT
# and also against keywords in the task NAME.

TASK_TYPE_COLORS = {
    "removal":        (0.9, 0.2, 0.2),    # red
    "dismantle":      (0.9, 0.2, 0.2),    # red
    "maintenance":    (1.0, 0.8, 0.0),    # yellow
    "consolidation":  (1.0, 0.6, 0.0),    # orange
    "installation":   (0.2, 0.8, 0.2),    # green
    "transport":      (0.4, 0.6, 1.0),    # blue
}

DEFAULT_OUTLINE_COLOR = (1.0, 0.6, 0.0)   # orange — Omniverse default

_OUTLINE_SETTINGS_PATH = "/persistent/app/viewport/outline/color"


def _classify_task_type(task: dict) -> str:
    """
    Determine the task type from WORKTYPE_PROJECT and task NAME.
    Returns the matched type key or empty string.
    """
    worktype = (task.get("WORKTYPE_PROJECT") or "").strip().lower()
    name = (task.get("NAME") or "").strip().lower()

    # Check worktype first
    for key in TASK_TYPE_COLORS:
        if key in worktype:
            return key

    # Then check task name for keywords
    for key in TASK_TYPE_COLORS:
        if key in name:
            return key

    return ""


def _get_task_color(task: dict):
    """Get the (R, G, B) color for a task based on its type."""
    task_type = _classify_task_type(task)
    return TASK_TYPE_COLORS.get(task_type, DEFAULT_OUTLINE_COLOR)


def _set_selection_outline_color(r: float, g: float, b: float):
    """Change the viewport selection outline color."""
    settings = carb.settings.get_settings()
    settings.set(_OUTLINE_SETTINGS_PATH, [r, g, b, 1.0])


def _reset_selection_outline_color():
    """Reset to default Omniverse outline color."""
    r, g, b = DEFAULT_OUTLINE_COLOR
    _set_selection_outline_color(r, g, b)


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
        self._selected_task = None
        self._selected_task_id = None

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

        # Clear task selection when switching objects
        if selected_path != self._selected_prim_path:
            if self._selected_task_id is not None:
                _reset_selection_outline_color()
            self._selected_task = None
            self._selected_task_id = None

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

            assembly_text = "Assembly: -"
            if self._assembly_item:
                assembly_def = self._assembly_item.get("definition") or "Unknown"
                assembly_doc = self._assembly_item.get("document_number") or "No document number"
                assembly_text = f"Assembly: {assembly_def} ({assembly_doc})"

            ui.Label(assembly_text, height=24, style={"color": 0xFFCCCCCC})

            item = self._selected_item
            if not item:
                ui.Spacer(height=6)
                ui.Label("No catalog entry matched this selection.", word_wrap=True)
                return

            # PLM collapsible section
            with ui.CollapsableFrame("PLM", collapsed=True):
                with ui.VStack(spacing=4):
                    self._add_row("Type", item.get("type"))
                    self._add_row("Document Number", item.get("document_number"))
                    self._add_row("Version", item.get("version"))
                    self._add_row("Definition", item.get("definition"))
                    self._add_row("Drawing Reference", item.get("cern_drawing_reference"))
                    self._add_row("State", item.get("state"))
                    self._add_row("Material", item.get("material"))
                    self._add_row("PLM ID", item.get("plm_id"))

            layout_keys = [
                "element_anchor", "element_dcum_start", "element_dcum_end", "element_description",
                "element_layout_name", "element_layout_type_name", "element_machine", "layout_anchor",
                "layout_dcum_valid_from_day", "layout_dcum_valid_from_tag", "layout_dcum_expiry_day",
                "layout_dcum_expiry_tag", "layout_description", "layout_detail",
                "layout_detail_description", "layout_detail_id", "layout_detail_text",
                "layout_doc_number", "layout_doc_ref_id", "layout_doc_revision", "layout_id",
                "layout_name", "layout_type_id", "layout_type_name", "layout_machine",
                "layout_model_transform_description", "layout_model_transform_id",
                "layout_model_transform_name",
            ]

            if self._has_any_value(item, layout_keys):
                with ui.CollapsableFrame("Layout", collapsed=True):
                    with ui.VStack(spacing=4):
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

            tasks = ops_api.get_tasks_for_element(
                element_name=element_layout_name,
            )

            if tasks:
                with ui.CollapsableFrame(f"Tasks ({len(tasks)})", collapsed=False):
                    with ui.VStack(spacing=2):
                        for task in tasks:
                            self._build_task_row(task)

    def _build_task_row(self, task: dict):
        """Build a clickable task row with color indicator."""
        task_id = task.get("ID", "")
        task_name = (task.get("NAME") or "Unnamed task").strip()
        task_type = _classify_task_type(task)
        color = _get_task_color(task)
        is_selected = (self._selected_task_id == task_id)

        # Color as 0xAARRGGBB for omni.ui
        color_int = (
            0xFF000000
            | (int(color[0] * 255) << 16)
            | (int(color[1] * 255) << 8)
            | int(color[2] * 255)
        )

        bg_color = 0xFF334A66 if is_selected else 0xFF2A2A2A
        border_color = color_int if is_selected else 0xFF3A3A3A

        with ui.ZStack(height=0):
            # Background
            ui.Rectangle(
                style={
                    "background_color": bg_color,
                    "border_color": border_color,
                    "border_width": 2 if is_selected else 1,
                    "border_radius": 4,
                },
            )

            with ui.VStack(spacing=2):
                ui.Spacer(height=4)

                with ui.HStack(spacing=6, height=20):
                    ui.Spacer(width=6)

                    # Color dot indicating task type
                    with ui.ZStack(width=12, height=12):
                        ui.Circle(
                            radius=6,
                            style={"background_color": color_int, "border_width": 0},
                        )
                    ui.Spacer(width=2)

                    # Task name — clickable
                    ui.Label(
                        task_name,
                        width=ui.Fraction(1),
                        elided_text=True,
                        style={
                            "font_size": 13,
                            "color": 0xFFFFFFFF if is_selected else 0xFFDADADA,
                        },
                    )

                # Type label and duration
                with ui.HStack(spacing=6, height=16):
                    ui.Spacer(width=26)
                    if task_type:
                        ui.Label(
                            task_type.capitalize(),
                            width=80,
                            style={"font_size": 11, "color": color_int},
                        )

                    duration = (task.get("DURATION") or "").strip()
                    if duration:
                        ui.Label(
                            duration,
                            width=60,
                            style={"font_size": 11, "color": 0xFF888888},
                        )

                    responsible = (task.get("TECHNICAL_RESPONSIBLE") or "").strip()
                    if responsible:
                        ui.Label(
                            responsible,
                            width=ui.Fraction(1),
                            elided_text=True,
                            style={"font_size": 11, "color": 0xFF888888},
                        )

                ui.Spacer(height=4)

            # Invisible click area covering the whole row
            ui.InvisibleButton(
                width=ui.Fraction(1),
                height=0,
                clicked_fn=lambda t=task, tid=task_id: self._on_task_clicked(t, tid),
            )

    def _on_task_clicked(self, task: dict, task_id: str):
        """Handle task selection — toggle and update outline color."""
        if self._selected_task_id == task_id:
            # Deselect
            self._selected_task = None
            self._selected_task_id = None
            _reset_selection_outline_color()
            print(f"[InfoWindow] Deselected task, outline reset to default")
        else:
            # Select
            self._selected_task = task
            self._selected_task_id = task_id
            color = _get_task_color(task)
            _set_selection_outline_color(*color)
            task_type = _classify_task_type(task)
            print(
                f"[InfoWindow] Selected task '{task.get('NAME', '')}' "
                f"type='{task_type}' color={color}"
            )

        # Rebuild to update visual selection state
        self._rebuild_content()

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
