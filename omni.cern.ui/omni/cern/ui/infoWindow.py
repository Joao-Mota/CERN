import asyncio

import omni.ui as ui
import omni.usd
import omni.kit.app
from pxr import Sdf
from omni.cern.ops import api as ops_api


def _prim_name(path: str) -> str:
    if not path:
        return ""
    return path.rsplit("/", 1)[-1]


# ---------------------------------------------------------------------------
# Task type → outline color mapping
# ---------------------------------------------------------------------------

TASK_TYPE_COLORS = {
    "removal":        (0.9, 0.2, 0.2),    # red
    "dismantle":      (0.9, 0.2, 0.2),    # red
    "maintenance":    (1.0, 0.8, 0.0),    # yellow
    "consolidation":  (1.0, 0.6, 0.0),    # orange
    "installation":   (0.2, 0.8, 0.2),    # green
    "transport":      (0.4, 0.6, 1.0),    # blue
}

CONTENT_SPACING = 0
SECTION_SPACING = 0
TASK_LIST_SPACING = 3
TASK_CARD_HEIGHT = 56
TASK_BUTTON_HEIGHT = 52
ASSEMBLY_CARD_MIN_HEIGHT = 164
BLOCK_SPACING = 8
SECTION_BLOCK_SPACING = 8

DEFAULT_OUTLINE_COLOR = (1.0, 0.6, 0.0)


def _classify_task_type(task: dict) -> str:
    """
    Determine the task type from WORKTYPE_PROJECT and task NAME.
    Returns the matched type key or empty string.
    """
    worktype = (task.get("WORKTYPE_PROJECT") or "").strip().lower()
    name = (task.get("NAME") or "").strip().lower()

    for key in TASK_TYPE_COLORS:
        if key in worktype:
            return key

    for key in TASK_TYPE_COLORS:
        if key in name:
            return key

    return ""


def _get_task_color(task: dict):
    task_type = _classify_task_type(task)
    return TASK_TYPE_COLORS.get(task_type, DEFAULT_OUTLINE_COLOR)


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

        self._rebuild_task = None

        ctx = omni.usd.get_context()
        self._task_selection_group = ctx.register_selection_group() if ctx else 0

        self._update_sub = omni.kit.app.get_app().get_update_event_stream().create_subscription_to_pop(
            self._on_update,
            name="omni.cern.ui.info_window.update",
        )

        with self._window.frame:
            with ui.VStack(spacing=0):
                self._scroll = ui.ScrollingFrame(
                    horizontal_scrollbar_policy=ui.ScrollBarPolicy.SCROLLBAR_ALWAYS_OFF,
                    vertical_scrollbar_policy=ui.ScrollBarPolicy.SCROLLBAR_AS_NEEDED,
                )
                with self._scroll:
                    self._content = ui.VStack(spacing=CONTENT_SPACING)

        self.refresh(force=True)

    def destroy(self):
        try:
            if self._rebuild_task and not self._rebuild_task.done():
                self._rebuild_task.cancel()
        except Exception:
            pass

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

    async def _rebuild_content_next_frame(self):
        try:
            await omni.kit.app.get_app().next_update_async()
            self._rebuild_content()
        finally:
            self._rebuild_task = None

    def _schedule_rebuild(self):
        if self._rebuild_task and not self._rebuild_task.done():
            return
        self._rebuild_task = asyncio.ensure_future(self._rebuild_content_next_frame())

    def refresh(self, force=False):
        selected_path = self._get_selected_prim_path()

        if not force and selected_path == self._selected_prim_path:
            return

        self._ensure_catalog_cache()

        if selected_path != self._selected_prim_path:
            # Clear group from old path and deselect task
            if self._selected_task_id is not None and self._selected_prim_path:
                self._clear_task_group_from_path(self._selected_prim_path)
                self._reset_outline_width()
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

        # Use the promoted path to find the item with the richest data
        promoted = self._context_assembly_path or selected_path
        self._selected_item, _ = self._find_item_for_selected_path(promoted)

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

    def _set_task_outline_color(self, color, thick: bool = True):
        ctx = omni.usd.get_context()
        if ctx is None or not self._task_selection_group:
            return

        r, g, b = color

        try:
            ctx.set_selection_group_outline_color(self._task_selection_group, [r, g, b, 1.0])
        except TypeError:
            ctx.set_selection_group_outline_color(self._task_selection_group, r, g, b, 1.0)

        import carb
        settings = carb.settings.get_settings()
        settings.set("/persistent/app/viewport/outline/width", 8 if thick else 2)

        try:
            ctx.set_selection_group_shade_color(self._task_selection_group, [0.0, 0.0, 0.0, 0.0])
        except TypeError:
            ctx.set_selection_group_shade_color(self._task_selection_group, 0.0, 0.0, 0.0, 0.0)

    def _reset_outline_width(self):
        """Reset outline width back to default."""
        import carb
        settings = carb.settings.get_settings()
        settings.set("/persistent/app/viewport/outline/width", 2)

    def _apply_task_group_to_current_selection(self, enabled: bool):
        ctx = omni.usd.get_context()
        if ctx is None:
            return

        selection = ctx.get_selection()
        if selection is None:
            return

        paths = selection.get_selected_prim_paths()
        if not paths:
            return

        group_id = self._task_selection_group if enabled else 0

        for path in paths:
            try:
                ctx.set_selection_group(group_id, path)
            except TypeError:
                ctx.set_selection_group(path, group_id)

    def _clear_task_group_from_path(self, path: str):
        if not path:
            return

        ctx = omni.usd.get_context()
        if ctx is None:
            return

        try:
            ctx.set_selection_group(0, path)
        except TypeError:
            ctx.set_selection_group(path, 0)
        except Exception:
            pass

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
        """
        Walk up from the selected prim and find the best catalog entry.

        Priority:
          1. The highest ancestor with PLM data (document_number, plm_id)
          2. The highest ancestor with layout data (element_layout_name)
          3. The nearest catalogued ancestor (fallback)
        """
        if not prim_path or not self._catalog_by_path:
            return None, None

        # Collect all catalogued ancestors from the selected path upward
        ancestors = []
        current = Sdf.Path(prim_path)
        while current and not current.IsAbsoluteRootPath():
            candidate = current.pathString
            item = self._catalog_by_path.get(candidate)
            if item:
                ancestors.append((candidate, item))
            current = current.GetParentPath()
            if not current or current.IsAbsoluteRootPath():
                break

        if not ancestors:
            return None, None

        # Pick the best ancestor: prefer the one with the most metadata
        # Walk from outermost (highest) to innermost — return the first
        # one that has PLM or layout data
        for path, item in reversed(ancestors):
            if item.get("document_number") or item.get("plm_id"):
                return item, path

        for path, item in reversed(ancestors):
            if item.get("element_layout_name"):
                return item, path

        # Fallback: return the nearest (innermost) catalogued ancestor
        return ancestors[0]

    def _find_promoted_selection_path(self, prim_path):
        """
        Find the best prim path to use as the selection context.

        Walks up from the viewport selection and returns the highest
        ancestor that has meaningful data (PLM, layout, or assembly type).
        This is what determines which object's info is shown in the panel.
        """
        if not prim_path or not self._catalog_by_path:
            return prim_path

        item, best_path = self._find_item_for_selected_path(prim_path)
        return best_path or prim_path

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

            item = self._selected_item
            if not item:
                ui.Label("No catalog entry matched this selection.", word_wrap=True)
                return

            # -------------------------
            # Tasks first
            # -------------------------
            element_layout_name = item.get("element_layout_name")
            document_number = item.get("document_number")
            tasks = ops_api.get_tasks_for_element(
                element_name=element_layout_name,
                document_number=document_number,
                prim_name=_prim_name(self._selected_prim_path),
            )

            # -------------------------
            # Assembly info
            # -------------------------
            if self._assembly_item and self._has_any_value(self._assembly_item, [
                "document_number", "plm_id", "element_layout_name", "layout_name",
            ]):
                self._build_assembly_card(self._assembly_item)

            if tasks:
                ui.Spacer(height=BLOCK_SPACING)
                with ui.CollapsableFrame(f"Tasks ({len(tasks)})", collapsed=False):
                    with ui.VStack(spacing=TASK_LIST_SPACING):
                        for task in tasks:
                            self._build_task_row(task)

            # -------------------------
            # PLM block
            # -------------------------
            if self._assembly_item or tasks:
                ui.Spacer(height=BLOCK_SPACING)
            with ui.CollapsableFrame("PLM", collapsed=True, height=0):
                with ui.VStack(spacing=SECTION_SPACING):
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
                ui.Spacer(height=SECTION_BLOCK_SPACING)
                with ui.CollapsableFrame("Layout", collapsed=True, height=0):
                    with ui.VStack(spacing=SECTION_SPACING):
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

            region_keys = [
                "region_fullname", "region_cell", "region_floor",
                "region_side", "region_ip", "region_s_start", "region_s_end",
            ]

            if self._has_any_value(item, region_keys):
                ui.Spacer(height=SECTION_BLOCK_SPACING)
                with ui.CollapsableFrame("Region", collapsed=True, height=0):
                    with ui.VStack(spacing=SECTION_SPACING):
                        self._add_row("Region Full Name", item.get("region_fullname"))
                        self._add_row("Region Cell", item.get("region_cell"))
                        self._add_row("Region Floor", item.get("region_floor"))
                        self._add_row("Region Side", item.get("region_side"))
                        self._add_row("Region IP", item.get("region_ip"))
                        self._add_row("Region S Start", item.get("region_s_start"))
                        self._add_row("Region S End", item.get("region_s_end"))

    def _build_task_row(self, task: dict):
        task_id = task.get("ID", "")
        task_name = (task.get("NAME") or "Unnamed task").strip()
        task_type = _classify_task_type(task)
        color = _get_task_color(task)
        is_selected = bool(task_id and self._selected_task_id and self._selected_task_id == task_id)

        if is_selected:
            print(f"[task_row] SELECTED: task_id={task_id!r} name={task_name!r}")

        color_int = (
            0xFF000000
            | (int(color[2] * 255) << 16)
            | (int(color[1] * 255) << 8)
            | int(color[0] * 255)
        )

        bg = 0xFF444444 if is_selected else 0xFF2A2A2A
        border = color_int if is_selected else 0xFF3A3A3A

        # Build button label text
        parts = [task_type.capitalize()] if task_type else []
        duration = (task.get("DURATION") or "").strip()
        if duration:
            parts.append(duration)
        responsible = (task.get("TECHNICAL_RESPONSIBLE") or "").strip()
        if responsible:
            parts.append(responsible)
        subtitle = " · ".join(parts)
        btn_text = f"{task_name}\n{subtitle}" if subtitle else task_name

        # Hover frame wraps the whole row
        hover_frame = ui.Frame()
        hover_frame.set_mouse_hovered_fn(
            lambda hovered, t=task, c=color: self._on_task_hovered(hovered, t, c)
        )
        with hover_frame:
            with ui.VStack(spacing=0):
                with ui.HStack(spacing=0, height=56):
                    # Color bar
                    ui.Rectangle(
                        width=5,
                        style={
                            "background_color": color_int,
                            "border_radius": 2,
                        },
                    )
                    ui.Spacer(width=3)
                    # Clickable button
                    ui.Button(
                        btn_text,
                        width=ui.Fraction(1),
                        height=54,
                        clicked_fn=lambda t=task, tid=task_id: self._on_task_clicked(t, tid),
                        style={
                            "Button": {
                                "background_color": bg,
                                "border_color": border,
                                "border_width": 2 if is_selected else 1,
                                "border_radius": 4,
                                "color": 0xFFFFFFFF if is_selected else 0xFFEAEAEA,
                                "font_size": 12,
                                "alignment": ui.Alignment.LEFT_CENTER,
                                "padding": 10,
                            },
                            "Button:hovered": {
                                "background_color": 0xFF3D3D3D,
                                "border_color": color_int,
                                "border_width": 2,
                                "border_radius": 4,
                                "color": 0xFFFFFFFF,
                                "font_size": 12,
                                "alignment": ui.Alignment.LEFT_CENTER,
                                "padding": 10,
                            },
                        },
                    )

                # Expanded details when selected
                if is_selected:
                    with ui.VStack(spacing=0):
                        ui.Rectangle(height=1, style={"background_color": color_int})
                        with ui.ZStack(height=0):
                            ui.Rectangle(
                                style={
                                    "background_color": 0xFF333333,
                                    "border_color": 0xFF444444,
                                    "border_width": 1,
                                    "border_radius": 0,
                                },
                            )
                            with ui.VStack(spacing=3):
                                ui.Spacer(height=6)
                                self._build_task_detail_row("Start", task.get("START"))
                                self._build_task_detail_row("Finish", task.get("FINISH"))
                                self._build_task_detail_row("Duration", task.get("DURATION"))
                                self._build_task_detail_row("Responsible", task.get("TECHNICAL_RESPONSIBLE"))
                                self._build_task_detail_row("Work Type", task.get("WORKTYPE_PROJECT"))
                                self._build_task_detail_row("Location", task.get("LOCATION"))
                                self._build_task_detail_row("Constraint", task.get("CONSTRAINT_TYPE"))
                                self._build_task_detail_row("% Complete", task.get("PERCENT_COMPLETE"))
                                ui.Spacer(height=6)

    def _build_task_detail_row(self, label: str, value):
        """Single key-value row inside an expanded task."""
        if value is None or str(value).strip() == "" or str(value).strip() == "0":
            return
        with ui.HStack(height=18, spacing=6):
            ui.Spacer(width=14)
            ui.Label(
                f"{label}:",
                width=100,
                style={"font_size": 11, "color": 0xFF999999},
            )
            ui.Label(
                str(value).strip(),
                width=ui.Fraction(1),
                elided_text=True,
                style={"font_size": 11, "color": 0xFFDADADA},
            )
            ui.Spacer(width=8)

    def _on_task_hovered(self, hovered: bool, task: dict, color):
        """Preview the task outline color on hover."""
        if hovered:
            self._set_task_outline_color(color, thick=True)
            self._apply_task_group_to_current_selection(True)
        else:
            if self._selected_task_id and self._selected_task:
                selected_color = _get_task_color(self._selected_task)
                self._set_task_outline_color(selected_color, thick=True)
                self._apply_task_group_to_current_selection(True)
            else:
                self._apply_task_group_to_current_selection(False)
                self._set_task_outline_color(DEFAULT_OUTLINE_COLOR, thick=False)

    def _build_assembly_card(self, assembly_item: dict):
        assembly_type = assembly_item.get("type") or "Unknown type"
        assembly_title = (
            assembly_item.get("element_description")
            or assembly_item.get("definition")
            or assembly_item.get("layout_description")
            or _prim_name(assembly_item.get("prim_path") or "")
            or "Assembly"
        )
        assembly_region = assembly_item.get("region_fullname") or ""
        assembly_doc = assembly_item.get("document_number") or "No document number"
        assembly_version = assembly_item.get("version") or "No version"
        assembly_layout_name = assembly_item.get("element_layout_name") or "No layout name"
        assembly_valid_from = assembly_item.get("layout_dcum_valid_from_day") or "Unknown"
        assembly_expiry_date = assembly_item.get("layout_dcum_expiry_day") or "Open"
        assembly_expiry_tag = assembly_item.get("layout_dcum_expiry_tag") or "No expiry tag"

        with ui.ZStack(height=ASSEMBLY_CARD_MIN_HEIGHT):
            ui.Rectangle(
                style={
                    "background_color": 0xFF332213,
                    "border_color": 0xFF7B5931,
                    "border_width": 1,
                    "border_radius": 8,
                }
            )
            with ui.VStack(spacing=10):
                ui.Spacer(height=10)

                with ui.HStack(height=52, spacing=12):
                    ui.Spacer(width=12)
                    with ui.VStack(width=ui.Fraction(1), spacing=2):
                        ui.Label(
                            assembly_title,
                            word_wrap=True,
                            style={"color": 0xFFF0F6FF, "font_size": 18},
                        )
                    with ui.ZStack(width=150, height=36):
                        if assembly_region:
                            ui.Label(
                                assembly_region,
                                word_wrap=False,
                                elided_text=True,
                                style={"color": 0xFFC4A786, "font_size": 13},
                            )
                        ui.Label(
                            assembly_type,
                            alignment=ui.Alignment.CENTER,
                            word_wrap=True,
                            style={"color": 0xFFD8E8F8, "font_size": 13},
                        )
                    ui.Spacer(width=12)

                with ui.HStack(spacing=8, height=56):
                    ui.Spacer(width=12)
                    self._build_assembly_stat("Document Number", assembly_doc)
                    self._build_assembly_stat("Version", assembly_version)
                    self._build_assembly_stat("Layout Name", assembly_layout_name)
                    ui.Spacer(width=12)

                with ui.HStack(spacing=8, height=40):
                    ui.Spacer(width=12)
                    self._build_assembly_stat("Valid From", assembly_valid_from)
                    self._build_assembly_stat("Expiry", assembly_expiry_date)
                    self._build_assembly_stat("Expiry Tag", assembly_expiry_tag)
                    ui.Spacer(width=12)

                ui.Spacer(height=10)

    def _build_assembly_stat(self, label: str, value: str):
        with ui.ZStack(width=ui.Fraction(1)):
            ui.Rectangle(
                style={
                    "background_color": 0xFF281A0E,
                    "border_color": 0xFF5B4327,
                    "border_width": 1,
                    "border_radius": 6,
                }
            )
            with ui.VStack(spacing=2):
                ui.Spacer(height=6)
                with ui.HStack():
                    ui.Spacer(width=8)
                    ui.Label(
                        label,
                        style={"color": 0xFFBA9D7E, "font_size": 11},
                    )
                    ui.Spacer(width=8)
                with ui.HStack():
                    ui.Spacer(width=8)
                    ui.Label(
                        str(value),
                        word_wrap=True,
                        style={"color": 0xFFF0F6FF, "font_size": 13},
                    )
                    ui.Spacer(width=8)
                ui.Spacer(height=6)

    def _on_task_clicked(self, task: dict, task_id: str):
        """Toggle task selection — expands details and locks the outline color."""
        if self._selected_task_id == task_id:
            # Deselect — collapse details, reset outline
            self._selected_task = None
            self._selected_task_id = None
            self._apply_task_group_to_current_selection(False)
            self._reset_outline_width()
        else:
            # Select — expand details, lock outline color
            self._selected_task = task
            self._selected_task_id = task_id
            color = _get_task_color(task)
            self._set_task_outline_color(color, thick=True)
            self._apply_task_group_to_current_selection(True)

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
