from collections import defaultdict
import re

import omni.ui as ui
import omni.usd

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


class HierarchyWindow:
    def __init__(self, title="CERN Hierarchy"):
        self._search_results = []
        self._selected_result_path = None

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

                with ui.ScrollingFrame(
                    height=ui.Fraction(1),
                    horizontal_scrollbar_policy=ui.ScrollBarPolicy.SCROLLBAR_ALWAYS_OFF,
                    vertical_scrollbar_policy=ui.ScrollBarPolicy.SCROLLBAR_AS_NEEDED,
                ):
                    self._tree = ui.TreeView(
                        self._model,
                        root_visible=False,
                        header_visible=False,
                        columns_resizable=False,
                        keep_alive=True,
                        keep_expanded=False,
                        style=TREE_STYLE,
                    )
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

    def _apply_search_filter(self, results):
        self._search_results = results or []
        self._selected_result_path = None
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
        if classification == "broad_actionable":
            self._status_label.text = result.get(
                "clarification_text",
                f"Found {total} result(s). This broad set is actionable.",
            )
        elif result.get("requires_clarification"):
            self._status_label.text = result.get(
                "clarification_text",
                "I'm not sure. Did you mean one of these results?",
            )
        elif results:
            self._status_label.text = f"Found {total} result(s)."
        else:
            suggestion = result.get("suggestion")
            if suggestion:
                self._status_label.text = f'Did you mean "{suggestion}"?'
            else:
                self._status_label.text = "No results found."

    def _on_refresh(self):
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

        if event_type in (
            int(omni.usd.StageEventType.OPENED),
            int(omni.usd.StageEventType.CLOSED),
        ):
            self._model.refresh()
            if self.get_query_text():
                self.on_search()
            else:
                self._tree.keep_expanded = False
                self._refresh_counts()

    def _set_usd_selection(self, paths):
        ctx = omni.usd.get_context()
        if ctx and ctx.get_selection():
            ctx.get_selection().set_selected_prim_paths(paths, True)

    def _on_tree_selection_changed(self, items):
        if not items:
            return

        paths = [item.data["prim_path"] for item in items if item.data.get("prim_path")]
        if not paths:
            return

        self._selected_result_path = paths[0]
        self._set_usd_selection(paths)
