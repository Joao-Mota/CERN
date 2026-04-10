from collections import defaultdict
import re
import asyncio

import omni.kit.app
import omni.ui as ui
import omni.usd
from pathlib import Path
from pxr import UsdGeom

from omni.cern.ops import api as ops_api
from omni.cern.ops import state as ops_state
from omni.cern.ops.scene.visibility import _apply_visibility_map

_ICONS_DIR = str(Path(__file__).parent / "icons")

EXCLUDED_TYPE_NAMES = {"Mesh", "Scope", "Looks"}

TREE_STYLE = {
    "TreeView:selected": {
        "background_color": ui.color("#334A66"),
    },
    "TreeView.Item": {
        "margin_height": 1,
        "margin_width": 1,
        "font_size": 14,
        "color": ui.color("#DADADA"),
    },
    "TreeView.Item:selected": {
        "color": ui.color.white,
    },
    "Button": {
        "border_radius": 2,
    },
}

DEBUG_TREE_SCROLL = True


def _debug_tree(message: str):
    if DEBUG_TREE_SCROLL:
        print(f"[HierarchyWindow] {message}")

def _prim_name(path: str) -> str:
    if not path:
        return ""
    return path.rsplit("/", 1)[-1]


def _parent_path(path: str) -> str | None:
    if not path or path == "/":
        return None

    parent = path.rsplit("/", 1)[0]
    if not parent or parent == path:
        return None
    return parent


def _is_assembly(raw: dict) -> bool:
    return "assembly" in ((raw.get("type") or "").strip().lower())


def _make_primary_label(item: dict) -> str:
    return item.get("definition") or _prim_name(item.get("prim_path") or "")


class HierarchyItem(ui.AbstractItem):
    def __init__(self, data: dict):
        super().__init__()
        self.data = data
        self.label_model = ui.SimpleStringModel(data["label"])
        self.children = []


class HierarchyModel(ui.AbstractItemModel):
    def __init__(self):
        super().__init__()
        self._all_items = []
        self._visible_paths = None
        self._roots = []
        self._items_by_path = {}
        self.refresh()

    def _rebuild(self):
        self._roots = build_major_tree(self._all_items, visible_paths=self._visible_paths)
        self._items_by_path = {}
        self._index_items(self._roots)
        self._item_changed(None)

    def _index_items(self, items):
        for item in items:
            prim_path = item.data.get("prim_path")
            if prim_path:
                self._items_by_path[prim_path] = item
            children = getattr(item, "children", [])
            if children:
                self._index_items(children)

    def refresh(self):
        catalog = ops_api.load_catalog_for_stage() or {}
        self._all_items = catalog.get("items", []) or []
        self._rebuild()

    def set_visible_paths(self, visible_paths=None):
        self._visible_paths = set(visible_paths) if visible_paths else None
        self._rebuild()

    def get_item_children(self, item):
        if item is None:
            return self._roots
        return getattr(item, "children", [])

    def get_item_value_model_count(self, item):
        return 1

    def get_item_value_model(self, item, column_id):
        return item.label_model

    def can_item_have_children(self, item):
        return bool(getattr(item, "children", []))

    def get_item_by_path(self, path: str):
        return self._items_by_path.get(path)


def _compute_visible_tree_paths(
    all_paths: set[str],
    matched_paths: set[str],
    effective_parent_by_path: dict[str, str | None],
) -> set[str]:
    visible = set()

    for path in matched_paths:
        if path not in all_paths:
            continue

        current = path
        while current:
            if current in visible:
                break
            visible.add(current)
            current = effective_parent_by_path.get(current)

    return visible

def _make_secondary_label(raw: dict) -> str:
    document_number = (raw.get("document_number") or "").strip()
    version = (raw.get("version") or "").strip()

    if document_number and version:
        return f"{document_number}.{version}"
    if document_number:
        return document_number
    return ""

def build_major_tree(items: list[dict], visible_paths: set[str] | None = None) -> list[HierarchyItem]:
    by_path = {}
    children_by_parent = defaultdict(list)

    for item in items:
        prim_path = item.get("prim_path")
        if not prim_path:
            continue
        by_path[prim_path] = item

    def find_catalog_parent(path: str, raw_parent: str | None) -> str | None:
        candidate = raw_parent or _parent_path(path)
        while candidate and candidate != "/":
            if candidate in by_path:
                return candidate
            candidate = _parent_path(candidate)
        return None

    effective_parent_by_path = {}
    for prim_path, item in by_path.items():
        effective_parent = find_catalog_parent(prim_path, item.get("parent_path"))
        effective_parent_by_path[prim_path] = effective_parent
        children_by_parent[effective_parent].append(prim_path)

    for parent_path, child_paths in children_by_parent.items():
        child_paths.sort(
            key=lambda p: (
                0 if _is_assembly(by_path[p]) else 1,
                (_make_primary_label(by_path[p]) or "").lower(),
                p.lower(),
            )
        )

    allowed_paths = None
    if visible_paths is not None:
        allowed_paths = _compute_visible_tree_paths(
            all_paths=set(by_path.keys()),
            matched_paths=set(visible_paths),
            effective_parent_by_path=effective_parent_by_path,
        )

    root_paths = [p for p in by_path if effective_parent_by_path[p] is None]
    root_paths.sort(key=lambda p: ((_make_primary_label(by_path[p]) or "").lower(), p.lower()))

    roots: list[HierarchyItem] = []

    def visit(path: str, kept_parent: HierarchyItem | None):
        if allowed_paths is not None and path not in allowed_paths:
            return

        raw = by_path[path]

        if (raw.get("type") or "").strip() in EXCLUDED_TYPE_NAMES:
            return

        node = HierarchyItem(
            {
                "prim_path": path,
                "label": _make_primary_label(raw),
                "secondary_label": _make_secondary_label(raw),
                "is_assembly": _is_assembly(raw),
                "raw": raw,
            }
        )

        if kept_parent is None:
            roots.append(node)
        else:
            kept_parent.children.append(node)

        for child_path in children_by_parent.get(path, []):
            visit(child_path, node)

    for root_path in root_paths:
        visit(root_path, None)

    return roots


class HierarchyDelegate(ui.AbstractItemDelegate):
    def __init__(self):
        super().__init__()
        self._widgets_by_path = {}
        self._tree = None
        self._window = None
        self._visibility_buttons = {}

    def set_tree(self, tree):
        self._tree = tree

    def set_window(self, window):
        self._window = window

    def build_branch(self, model, item, column_id, level, expanded):
        pass

    def _make_visibility_button_style(self, is_visible: bool):
        icon_name = "visibility_on.svg" if is_visible else "visibility_off.svg"
        return {
            "image_url": f"{_ICONS_DIR}/{icon_name}",
            "margin": 0,
        }

    def build_widget(self, model, item, column_id, level, expanded):
        prim_path = item.data.get("prim_path")
        secondary_label = item.data.get("secondary_label") or ""
        is_assembly = bool(item.data.get("is_assembly"))
        has_children = model.can_item_have_children(item)
        can_toggle_visibility = bool(prim_path)

        row_visible = True
        if self._window is not None and prim_path:
            row_visible = self._window.is_path_effectively_visible(prim_path)

        label_color = 0xFFDADADA if row_visible else 0xFF7A7A7A
        secondary_color = 0xFF8E8E8E if row_visible else 0xFF666666

        indent_px = max(0, level) * 16
        line_color = 0x99D3D3D3

        with ui.HStack(height=22, spacing=0) as row:
            # Tree connector lines for each ancestor level (skip level 0 = root)
            for lvl in range(1, level):
                with ui.ZStack(width=16, height=22):
                    # Vertical line running down through this column
                    with ui.Placer(offset_x=7, offset_y=0):
                        ui.Rectangle(
                            width=1,
                            height=22,
                            style={"background_color": line_color, "border_width": 0},
                        )

            # Connector for the current item: horizontal branch (skip root level)
            if level > 1:
                with ui.ZStack(width=16, height=22):
                    # Vertical line (top half, connects to parent)
                    with ui.Placer(offset_x=7, offset_y=0):
                        ui.Rectangle(
                            width=1,
                            height=11,
                            style={"background_color": line_color, "border_width": 0},
                        )
                    # Horizontal line (branch to the item)
                    with ui.Placer(offset_x=7, offset_y=10):
                        ui.Rectangle(
                            width=9,
                            height=1,
                            style={"background_color": line_color, "border_width": 0},
                        )

            # Spacer between connector and arrow/label
            ui.Spacer(width=2)

            # Arrow immediately left of the name
            if has_children:
                def _toggle(i=item, e=expanded):
                    if self._tree is None:
                        return
                    if self._window is not None:
                        self._window.set_item_expanded(i, not e)
                        return
                    try:
                        self._tree.set_expanded(i, not e, False)
                    except Exception:
                        pass

                icon_name = "chevron_down.svg" if expanded else "chevron_right.svg"

                with ui.VStack(width=16, height=22, spacing=0):
                    ui.Spacer(height=ui.Fraction(1))
                    with ui.ZStack(width=16, height=16):
                        ui.Rectangle(
                            width=16,
                            height=16,
                            style={
                                "background_color": 0x18000000,
                                "corner_radius": 3,
                            },
                        )
                        ui.Button(
                            "",
                            image_url=f"{_ICONS_DIR}/{icon_name}",
                            image_width=15,
                            image_height=15,
                            width=16,
                            height=16,
                            clicked_fn=_toggle,
                            style={
                                "background_color": 0x00000000,
                                "border_width": 0,
                                "margin": 0,
                                "padding": 0,
                            },
                        )
                    ui.Spacer(height=ui.Fraction(1))
            else:
                ui.Spacer(width=16)

            # Padding between arrow and name
            ui.Spacer(width=6)

            # Main label area
            with ui.HStack(width=ui.Fraction(1), spacing=6):
                ui.Label(
                    item.data["label"],
                    alignment=ui.Alignment.LEFT_CENTER,
                    width=ui.Fraction(1),
                    style={"font_size": 14, "color": label_color},
                    elided_text=True,
                )
                if secondary_label:
                    ui.Label(
                        secondary_label,
                        alignment=ui.Alignment.RIGHT_CENTER,
                        width=0,
                        style={"font_size": 13, "color": secondary_color},
                    )

            # Focus button
            ui.Spacer(width=6)
            if prim_path:
                with ui.VStack(width=15, height=22, spacing=0):
                    ui.Spacer(height=ui.Fraction(1))
                    with ui.ZStack(width=15, height=15):
                        ui.Rectangle(
                            width=15,
                            height=15,
                            style={
                                "background_color": 0x14000000,
                                "corner_radius": 3,
                            },
                        )

                        ui.Button(
                            "",
                            width=15,
                            height=15,
                            image_width=15,
                            image_height=15,
                            clicked_fn=lambda p=prim_path: self._window.focus_path(p) if self._window else None,
                            style={
                                **self._make_focus_button_style(),
                                "background_color": 0x00000000,
                                "border_width": 0,
                                "margin": 0,
                                "padding": 0,
                            },
                            tooltip="Focus on this item",
                        )
                    ui.Spacer(height=ui.Fraction(1))
            else:
                ui.Spacer(width=22)

            # Visibility button
            ui.Spacer(width=6)
            if can_toggle_visibility:
                current_visible = True
                if self._window is not None and prim_path:
                    current_visible = self._window.is_path_effectively_visible(prim_path)

                with ui.VStack(width=15, height=22, spacing=0):
                    ui.Spacer(height=ui.Fraction(1))
                    with ui.ZStack(width=15, height=15):
                        ui.Rectangle(
                            width=15,
                            height=15,
                            style={
                                "background_color": 0x14000000,
                                "corner_radius": 3,
                            },
                        )

                        vis_btn = ui.Button(
                            "",
                            width=15,
                            height=15,
                            image_width=15,
                            image_height=15,
                            clicked_fn=lambda p=prim_path: self._window.toggle_path_visibility(p) if self._window else None,
                            style={
                                **self._make_visibility_button_style(current_visible),
                                "background_color": 0x00000000,
                                "border_width": 0,
                                "margin": 0,
                                "padding": 0,
                            },
                            tooltip="Hide/show this item",
                        )
                    ui.Spacer(height=ui.Fraction(1))

                if prim_path:
                    self._visibility_buttons[prim_path] = vis_btn
            else:
                ui.Spacer(width=22)

            ui.Spacer(width=6)

        if prim_path:
            self._widgets_by_path[prim_path] = row

    def refresh_visibility_button(self, prim_path: str, is_visible: bool):
        btn = self._visibility_buttons.get(prim_path)
        if btn is None:
            return
        try:
            btn.style = self._make_visibility_button_style(is_visible)
        except Exception:
            pass

    def refresh_all_visibility_buttons(self):
        if self._window is None:
            return
        for prim_path in list(self._visibility_buttons.keys()):
            self.refresh_visibility_button(prim_path, self._window.is_path_effectively_visible(prim_path))

    def get_widget_by_path(self, prim_path: str):
        return self._widgets_by_path.get(prim_path)

    def clear_cached_widgets(self):
        self._widgets_by_path.clear()
        self._visibility_buttons.clear()

    def _make_icon_button_style(self, icon_name: str):
        return {
            "image_url": f"{_ICONS_DIR}/{icon_name}",
            "margin": 0,
            "padding": 0,
        }

    def _make_focus_button_style(self):
        return self._make_icon_button_style("focus.svg")

    def _make_visibility_button_style(self, is_visible: bool):
        return self._make_icon_button_style(
            "visibility_on.svg" if is_visible else "visibility_off.svg"
        )


class HierarchyWindow:
    def __init__(self, title="CAD Tree"):
        self._search_results = []
        self._selected_result_path = None
        self._syncing_tree_from_scene = False
        self._syncing_scene_from_tree = False
        self._expanded_paths = set()

        self._window = ui.Window(title, width=460, height=760)

        with self._window.frame:
            self._window.frame.set_style({"Window": {"padding": 2}})

            with ui.VStack(spacing=2):
                with ui.HStack(spacing=4, height=26):
                    self._query_field = ui.StringField()
                    self._query_field.model.set_value("")
                    self._query_field.model.add_end_edit_fn(lambda *_: self.on_search())
                    ui.Button("Search", width=60, clicked_fn=self.on_search)

                with ui.HStack(spacing=4, height=16):
                    self._status_label = ui.Label(
                        "Browse hierarchy or search.",
                        width=ui.Fraction(1),
                        style={"font_size": 12},
                    )
                    self._counts_label = ui.Label(
                        "",
                        width=100,
                        style={"color": 0xFF888888, "font_size": 11},
                    )

                ui.Separator(height=1)

                self._model = HierarchyModel()
                self._delegate = HierarchyDelegate()
                self._delegate.set_window(self)

                with ui.ScrollingFrame(
                    height=ui.Fraction(1),
                    horizontal_scrollbar_policy=ui.ScrollBarPolicy.SCROLLBAR_ALWAYS_OFF,
                    vertical_scrollbar_policy=ui.ScrollBarPolicy.SCROLLBAR_AS_NEEDED,
                ) as tree_scroll:
                    self._tree_scroll = tree_scroll
                    self._tree = ui.TreeView(
                        self._model,
                        delegate=self._delegate,
                        root_visible=False,
                        header_visible=False,
                        columns_resizable=False,
                        keep_alive=True,
                        keep_expanded=False,
                        style=TREE_STYLE,
                    )
                    self._delegate.set_tree(self._tree)
                    self._tree.set_selection_changed_fn(self._on_tree_selection_changed)

        ops_state.subscribe(self._on_ops_event)

        self._stage_sub = omni.usd.get_context().get_stage_event_stream().create_subscription_to_pop(
            self._on_stage_event,
            name="omni.cern.ui.hierarchy.stage_listener",
        )

        self._refresh_counts()

    def destroy(self):
        try:
            ops_state.unsubscribe(self._on_ops_event)
        except Exception:
            pass

        self._stage_sub = None

        try:
            if getattr(self, "_tree", None):
                self._tree.set_selection_changed_fn(None)
        except Exception:
            pass

        try:
            if getattr(self, "_window", None):
                self._window.visible = False
                self._window.destroy()
        except Exception:
            pass

        self._tree = None
        self._model = None
        self._query_field = None
        self._status_label = None
        self._counts_label = None
        self._tree_scroll = None
        self._window = None

    def get_query_text(self) -> str:
        try:
            return self._query_field.model.get_value_as_string().strip()
        except Exception:
            return ""

    def result_paths(self):
        return [r.get("prim_path") for r in self._search_results if r.get("prim_path")]

    def _refresh_counts(self):
        catalog = ops_api.load_catalog_for_stage() or {}
        items = catalog.get("items", []) or []
        if self._search_results:
            self._counts_label.text = f"{len(self._search_results)} results"
        else:
            self._counts_label.text = f"{len(items)} items"

    def _set_usd_selection(self, paths, from_tree: bool = False):
        ctx = omni.usd.get_context()
        if not ctx or not ctx.get_selection():
            return

        if from_tree:
            self._syncing_scene_from_tree = True
            try:
                ctx.get_selection().set_selected_prim_paths(paths, True)
            finally:
                self._syncing_scene_from_tree = False
        else:
            ctx.get_selection().set_selected_prim_paths(paths, True)

    def _find_best_tree_path(self, prim_path: str):
        current = prim_path
        while current:
            if self._model.get_item_by_path(current) is not None:
                return current
            current = _parent_path(current)
        return None

    def _expand_to_tree_path(self, prim_path: str):
        chain = []
        current = _parent_path(prim_path)

        while current:
            item = self._model.get_item_by_path(current)
            if item is not None:
                chain.append(item)
            current = _parent_path(current)

        for item in reversed(chain):
            self.set_item_expanded(item, True)

    def set_item_expanded(self, item, expanded: bool):
        if item is None or self._tree is None:
            return

        prim_path = item.data.get("prim_path")
        if prim_path:
            if expanded:
                self._expanded_paths.add(prim_path)
            else:
                self._expanded_paths.discard(prim_path)

        try:
            self._tree.set_expanded(item, expanded, False)
        except Exception:
            _debug_tree(f"set_expanded failed for {prim_path} -> {expanded}")

    def _get_visible_row_index(self, prim_path: str):
        if self._model is None:
            return None

        visible_index = -1

        def visit(item):
            nonlocal visible_index
            visible_index += 1

            item_path = item.data.get("prim_path")
            if item_path == prim_path:
                return visible_index

            children = self._model.get_item_children(item) or []
            if not children:
                return None

            is_expanded = self._tree.keep_expanded or (item_path in self._expanded_paths)
            if not is_expanded:
                return None

            for child in children:
                found = visit(child)
                if found is not None:
                    return found
            return None

        for root in self._model.get_item_children(None) or []:
            found = visit(root)
            if found is not None:
                return found

        return None

    def _sync_tree_from_scene_selection(self):
        if self._syncing_scene_from_tree:
            _debug_tree("Skipping scene->tree sync because selection came from the tree")
            return

        ctx = omni.usd.get_context()
        if not ctx:
            _debug_tree("No USD context during scene->tree sync")
            return

        selected_paths = ctx.get_selection().get_selected_prim_paths()
        _debug_tree(f"Scene selection changed: {selected_paths}")
        if not selected_paths:
            self._syncing_tree_from_scene = True
            try:
                self._tree.clear_selection()
            finally:
                self._syncing_tree_from_scene = False
            _debug_tree("Cleared tree selection because the scene selection is empty")
            return

        selected_path = selected_paths[0]

        if self._model.get_item_by_path(selected_path) is None and self.get_query_text():
            _debug_tree(
                f"Selected path {selected_path} is hidden by search filter, clearing filter"
            )
            self._query_field.model.set_value("")
            self._apply_search_filter([])
            self._tree.keep_expanded = False

        target_path = self._find_best_tree_path(selected_path)
        if not target_path:
            _debug_tree(f"No tree path found for selected scene path {selected_path}")
            return

        _debug_tree(f"Resolved scene selection {selected_path} to tree path {target_path}")
        target_item = self._model.get_item_by_path(target_path)
        if target_item is None:
            _debug_tree(f"Tree item for {target_path} is missing from the model")
            return

        self._expand_to_tree_path(target_path)
        _debug_tree(f"Expanded ancestors for {target_path}")

        self._syncing_tree_from_scene = True
        try:
            self._tree.clear_selection()
            self._tree.toggle_selection(target_item)
        finally:
            self._syncing_tree_from_scene = False

        _debug_tree(f"Selected tree item for {target_path}, requesting scroll")
        self._scroll_tree_to_path(target_path)
        self._selected_result_path = target_path

    def _apply_search_filter(self, results):
        self._search_results = results or []
        self._selected_result_path = None
        if getattr(self, "_delegate", None):
            self._delegate.clear_cached_widgets()
        self._model.set_visible_paths(self.result_paths() or None)
        self._refresh_counts()
        self._refresh_visibility_buttons()

    def _select_tree_item_for_path(self, path: str):
        item = self._model.get_item_by_path(path)
        if item is None:
            return

        try:
            self._tree.clear_selection()
            self._tree.toggle_selection(item)
        except Exception:
            pass

    def _scroll_tree_to_path(self, prim_path: str):
        _debug_tree(f"Starting async tree scroll for {prim_path}")
        asyncio.ensure_future(self._scroll_tree_to_path_async(prim_path))

    async def _scroll_tree_to_path_async(self, prim_path: str):
        app = omni.kit.app.get_app()
        did_set_scroll = False

        for attempt in range(12):
            try:
                self._tree.dirty_widgets()
            except Exception:
                _debug_tree(f"dirty_widgets() failed on attempt {attempt + 1} for {prim_path}")

            await app.next_update_async()

            row_index = self._get_visible_row_index(prim_path)
            if row_index is not None and self._tree_scroll is not None:
                try:
                    row_height = 22
                    viewport_height = max(float(self._tree_scroll.computed_height), row_height)
                    desired_scroll = max(
                        0.0,
                        row_index * row_height - (viewport_height - row_height) * 0.5,
                    )
                    scroll_max = max(float(self._tree_scroll.scroll_y_max), 0.0)
                    clamped_scroll = min(desired_scroll, scroll_max)

                    if desired_scroll > 0.0 and scroll_max <= 0.0:
                        _debug_tree(
                            f"Scroll attempt {attempt + 1}: row {row_index} needs scroll "
                            f"but scroll_y_max is still 0, waiting for layout"
                        )
                    else:
                        self._tree_scroll.scroll_y = clamped_scroll
                        did_set_scroll = True
                        try:
                            self._tree.dirty_widgets()
                        except Exception:
                            _debug_tree(
                                f"Scroll attempt {attempt + 1}: dirty_widgets after scroll failed for {prim_path}"
                            )
                        await app.next_update_async()
                        _debug_tree(
                            f"Scroll attempt {attempt + 1}: set scroll_y={self._tree_scroll.scroll_y} "
                            f"for row {row_index} (max={scroll_max})"
                        )
                except Exception:
                    _debug_tree(
                        f"Scroll attempt {attempt + 1}: direct ScrollingFrame scroll failed for {prim_path}"
                    )

            row_widget = self._delegate.get_widget_by_path(prim_path)
            if row_widget is None:
                if did_set_scroll:
                    _debug_tree(
                        f"Scroll attempt {attempt + 1}: waiting for row widget after direct scroll for {prim_path}"
                    )
                else:
                    _debug_tree(f"Scroll attempt {attempt + 1}: no row widget yet for {prim_path}")
                continue

            try:
                row_widget.scroll_here_y(0.5)
                _debug_tree(f"Scroll attempt {attempt + 1}: scrolled {prim_path} to center")
            except Exception:
                _debug_tree(f"Scroll attempt {attempt + 1}: scroll_here_y failed for {prim_path}")
            return

        _debug_tree(f"Gave up scrolling {prim_path}: row widget never became available")

    def _get_stage_and_prim(self, prim_path: str):
        ctx = omni.usd.get_context()
        stage = ctx.get_stage() if ctx else None
        if stage is None:
            return None, None
        prim = stage.GetPrimAtPath(prim_path)
        if not prim or not prim.IsValid():
            return stage, None
        return stage, prim

    def is_path_effectively_visible(self, prim_path: str) -> bool:
        _stage, prim = self._get_stage_and_prim(prim_path)
        if prim is None:
            return True
        try:
            imageable = UsdGeom.Imageable(prim)
            if not imageable:
                return True
            visibility = imageable.ComputeVisibility()
            return str(visibility) != "invisible"
        except Exception:
            return True

    def toggle_path_visibility(self, prim_path: str):
        stage, prim = self._get_stage_and_prim(prim_path)
        if stage is None or prim is None:
            return

        currently_visible = self.is_path_effectively_visible(prim_path)
        target_value = "invisible" if currently_visible else "inherited"
        applied = _apply_visibility_map(stage, {prim_path: target_value})
        if not applied:
            self._status_label.text = "Could not update visibility."
            return

        new_visible = self.is_path_effectively_visible(prim_path)
        self._delegate.refresh_visibility_button(prim_path, new_visible)
        self._status_label.text = (
            f"{'Shown' if new_visible else 'Hidden'} {_prim_name(prim_path)}."
        )

    def _refresh_visibility_buttons(self):
        if getattr(self, "_delegate", None):
            self._delegate.refresh_all_visibility_buttons()

    def on_search(self):
        text = self.get_query_text()
        if not text:
            self._apply_search_filter([])
            self._tree.keep_expanded = False
            self._status_label.text = "Showing full hierarchy."
            return

        result = ops_api.search_text(text)
        if not result.get("ok"):
            self._apply_search_filter([])
            self._tree.keep_expanded = False
            self._status_label.text = f"Search failed: {result.get('error', 'unknown_error')}"
            return

        results = result.get("results", [])
        total = result.get("count", len(results))
        matched_paths = [r.get("prim_path") for r in results if r.get("prim_path")]

        self._apply_search_filter(results)
        self._tree.keep_expanded = bool(matched_paths)

        if len(matched_paths) == 1:
            selected_prim_path = matched_paths[0]
            self._selected_result_path = selected_prim_path
            self._select_tree_item_for_path(selected_prim_path)
            self._set_usd_selection([selected_prim_path], from_tree=True)

        classification = result.get("classification")

        if results:
            if classification == "broad_actionable":
                self._status_label.text = f"Found {total} result(s)."
            elif result.get("requires_clarification"):
                self._status_label.text = f"Found {total} possible match(es)."
            else:
                self._status_label.text = f"Found {total} result(s)."
        else:
            suggestion = result.get("suggestion")
            if suggestion:
                self._status_label.text = f'Did you mean "{suggestion}"?'
            else:
                self._status_label.text = "No results found."

    def _on_refresh(self):
        if getattr(self, "_delegate", None):
            self._delegate.clear_cached_widgets()
        self._model.refresh()
        self._refresh_counts()
        self._refresh_visibility_buttons()
        if self.get_query_text():
            self.on_search()
        else:
            self._tree.keep_expanded = False

    def _on_ops_event(self, event_name, payload):
        if event_name == ops_state.SEARCH_PERFORMED:
            results = (payload or {}).get("results", [])
            query = (payload or {}).get("query", "")
            count = (payload or {}).get("count", len(results))

            self._apply_search_filter(results)
            self._tree.keep_expanded = bool(results)

            # Update the search field to show what was searched
            try:
                self._query_field.model.set_value(query)
            except Exception:
                pass

            if results:
                self._status_label.text = f"Found {count} result(s) for '{query}'."
            else:
                self._status_label.text = f"No results found for '{query}'."
            return

        if event_name in (
            ops_state.CATALOG_STATUS_CHANGED,
            ops_state.RESET,
            ops_state.VIEW_STATE_CHANGED,
        ):
            if getattr(self, "_delegate", None):
                self._delegate.clear_cached_widgets()
            self._model.refresh()
            self._refresh_visibility_buttons()
            if self.get_query_text():
                self.on_search()
            else:
                self._tree.keep_expanded = False
                self._refresh_counts()

    def _on_stage_event(self, event):
        try:
            event_type = int(event.type)
        except Exception:
            return

        if event_type == int(omni.usd.StageEventType.SELECTION_CHANGED):
            self._sync_tree_from_scene_selection()
            return

        if event_type in (
            int(omni.usd.StageEventType.OPENED),
            int(omni.usd.StageEventType.CLOSED),
        ):
            if getattr(self, "_delegate", None):
                self._delegate.clear_cached_widgets()
            self._model.refresh()
            self._refresh_visibility_buttons()
            if self.get_query_text():
                self.on_search()
            else:
                self._tree.keep_expanded = False
                self._refresh_counts()

    def _on_tree_selection_changed(self, items):
        if self._syncing_tree_from_scene:
            return

        if not items:
            return

        paths = [item.data["prim_path"] for item in items if item.data.get("prim_path")]
        if not paths:
            return

        self._selected_result_path = paths[0]
        self._set_usd_selection(paths, from_tree=True)

    def focus_path(self, prim_path: str):
        if not prim_path:
            return

        try:
            ops_api.scene_focus_on([prim_path])
            self._status_label.text = f"Focused on {_prim_name(prim_path)}."
        except Exception as e:
            self._status_label.text = f"Could not focus on {_prim_name(prim_path)}: {e}"
