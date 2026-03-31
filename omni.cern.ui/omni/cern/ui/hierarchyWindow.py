from collections import defaultdict
import re

import omni.ui as ui
import omni.usd
import asyncio
import omni.kit.app

from omni.cern.ops import api as ops_api
from omni.cern.ops import state as ops_state


EXCLUDED_TYPE_NAMES = {"Mesh", "Scope", "Looks"}

TREE_STYLE = {
    "TreeView:selected": {
        "background_color": ui.color("#3D5A80"),
    },
    "TreeView.Item": {
        "margin_height": 1,
        "margin_width": 6,
        "font_size": 15,
        "color": ui.color("#DADADA"),
    },
    "TreeView.Item:selected": {
        "color": ui.color.white,
    },
}

def _prim_name(path: str) -> str:
    if not path:
        return ""
    return path.rsplit("/", 1)[-1]


def _parent_path(path: str) -> str | None:
    if not path or path == "/":
        return None

    parent = path.rsplit("/", 1)[0]
    if not parent:
        return None

    if parent == path:
        return None

    return parent


def make_label(item: dict) -> str:
    doc = item.get("document_number")
    definition = item.get("definition") or _prim_name(item.get("prim_path") or "")
    if doc:
        return f"{definition} ({doc})"
    return definition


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
    """
    Keep every matched path plus its catalogued ancestors so the filtered tree still
    preserves enough hierarchy context.
    """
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


def build_major_tree(items: list[dict], visible_paths: set[str] | None = None) -> list[HierarchyItem]:
    by_path = {}
    children_by_parent = defaultdict(list)

    for item in items:
        prim_path = item.get("prim_path")
        if not prim_path:
            continue
        by_path[prim_path] = item

    def find_catalog_parent(path: str, raw_parent: str | None) -> str | None:
        candidate = raw_parent
        if not candidate and path:
            candidate = _parent_path(path)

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

    allowed_paths = None
    if visible_paths is not None:
        allowed_paths = _compute_visible_tree_paths(
            all_paths=set(by_path.keys()),
            matched_paths=set(visible_paths),
            effective_parent_by_path=effective_parent_by_path,
        )

    root_paths = []
    for prim_path in by_path:
        if effective_parent_by_path[prim_path] is None:
            root_paths.append(prim_path)

    roots: list[HierarchyItem] = []

    def visit(path: str, kept_parent: HierarchyItem | None):
        if allowed_paths is not None and path not in allowed_paths:
            return

        raw = by_path[path]

        if raw.get("document_number") is None and re.match(r"^ST\d", raw.get("definition", "")):
            for child_path in children_by_parent.get(path, []):
                visit(child_path, kept_parent)
            return

        if (raw.get("type") or "").strip() in EXCLUDED_TYPE_NAMES:
            return

        node = HierarchyItem(
            {
                "prim_path": path,
                "label": make_label(raw),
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

    def set_tree(self, tree):
        self._tree = tree

    def build_branch(self, model, item, column_id, level, expanded):
        ui.Spacer(width=level * 16)

        if not model.can_item_have_children(item):
            ui.Spacer(width=16)
            return

        def _toggle():
            if self._tree is None:
                return
            try:
                self._tree.set_expanded(item, not expanded, False)
            except Exception:
                pass

        with ui.HStack(width=16, height=16):
            ui.Button(
                "-" if expanded else "+",
                width=16,
                height=16,
                clicked_fn=_toggle,
            )

    def build_widget(self, model, item, column_id, level, expanded):
        prim_path = item.data.get("prim_path")

        with ui.HStack(height=24, spacing=6) as row:
            ui.Label(
                item.data["label"],
                alignment=ui.Alignment.LEFT_CENTER,
                style={"font_size": 16},
            )

        if prim_path:
            self._widgets_by_path[prim_path] = row

    def get_widget_by_path(self, prim_path: str):
        return self._widgets_by_path.get(prim_path)

    def clear_cached_widgets(self):
        self._widgets_by_path.clear()

class HierarchyWindow:
    def __init__(self, title="CERN Hierarchy"):
        self._search_results = []
        self._selected_result_path = None
        self._syncing_tree_from_scene = False

        self._window = ui.Window(title, width=420, height=760)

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

                with ui.ScrollingFrame(
                    height=ui.Fraction(1),
                    horizontal_scrollbar_policy=ui.ScrollBarPolicy.SCROLLBAR_ALWAYS_OFF,
                    vertical_scrollbar_policy=ui.ScrollBarPolicy.SCROLLBAR_AS_NEEDED,
                ):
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

    def _set_usd_selection(self, paths):
        ctx = omni.usd.get_context()
        if ctx and ctx.get_selection():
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
            self._tree.set_expanded(item, True, False)

    def _sync_tree_from_scene_selection(self):
        ctx = omni.usd.get_context()
        if not ctx:
            return

        selected_paths = ctx.get_selection().get_selected_prim_paths()
        if not selected_paths:
            self._syncing_tree_from_scene = True
            try:
                self._tree.clear_selection()
            finally:
                self._syncing_tree_from_scene = False
            return

        selected_path = selected_paths[0]

        # If search is active and the selected path is outside the filtered tree,
        # reset the filter so the item can appear.
        if self._model.get_item_by_path(selected_path) is None and self.get_query_text():
            self._query_field.model.set_value("")
            self._apply_search_filter([])
            self._tree.keep_expanded = False

        target_path = self._find_best_tree_path(selected_path)
        if not target_path:
            return

        target_item = self._model.get_item_by_path(target_path)
        if target_item is None:
            return

        self._expand_to_tree_path(target_path)

        self._syncing_tree_from_scene = True
        try:
            self._tree.clear_selection()
            self._tree.toggle_selection(target_item)
        finally:
            self._syncing_tree_from_scene = False

        self._scroll_tree_to_path(target_path)
        self._selected_result_path = target_path

    def _apply_search_filter(self, results):
        self._search_results = results or []
        self._selected_result_path = None
        if getattr(self, "_delegate", None):
            self._delegate.clear_cached_widgets()
        self._model.set_visible_paths(self.result_paths() or None)
        self._refresh_counts()

    def _select_tree_item_for_path(self, path: str):
        item = self._model.get_item_by_path(path)
        if item is None:
            return

        try:
            self._tree.clear_selection()
            self._tree.toggle_selection(item)
        except Exception:
            # If TreeView selection fails for any reason, still keep USD selection in sync below.
            pass

    def _scroll_tree_to_path(self, prim_path: str):
        asyncio.ensure_future(self._scroll_tree_to_path_async(prim_path))

    async def _scroll_tree_to_path_async(self, prim_path: str):
        # Force visible widgets to rebuild after expansion/filter changes
        try:
            self._tree.dirty_widgets()
        except Exception:
            pass

        # Wait for UI to rebuild expanded rows
        await omni.kit.app.get_app().next_update_async()
        await omni.kit.app.get_app().next_update_async()

        row_widget = self._delegate.get_widget_by_path(prim_path)
        if row_widget is None:
            return

        try:
            row_widget.scroll_here_y(0.3)
        except Exception:
            pass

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

        # Important: since the filtered tree already contains only matched items + ancestors,
        # expanding all nodes gives exactly the "open until search results" behavior.
        self._tree.keep_expanded = bool(matched_paths)

        # If only one result, select it in the tree and in USD
        if len(matched_paths) == 1:
            selected_prim_path = matched_paths[0]
            self._selected_result_path = selected_prim_path
            self._select_tree_item_for_path(selected_prim_path)
            self._set_usd_selection([selected_prim_path])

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
        if self.get_query_text():
            self.on_search()
        else:
            self._tree.keep_expanded = False

    def _on_ops_event(self, event_name, payload):
        if event_name in (
            ops_state.CATALOG_STATUS_CHANGED,
            ops_state.RESET,
            ops_state.VIEW_STATE_CHANGED,
        ):
            if getattr(self, "_delegate", None):
                self._delegate.clear_cached_widgets()
            self._model.refresh()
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
        self._set_usd_selection(paths)
