from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from pxr import Usd, UsdGeom



# Path / root helpers

def _split_path_segments(path: str) -> List[str]:
    return [s for s in (path or "").split("/") if s]


def _is_path_under_root(root_path: str, path: str) -> bool:
    if not root_path or not path:
        return False
    if path == root_path:
        return True
    rp = root_path if root_path.endswith("/") else root_path + "/"
    return path.startswith(rp)


def _top_level_root_for_path(path: str) -> Optional[str]:
    segs = _split_path_segments(path)
    if not segs:
        return None
    return "/" + segs[0]


def _is_path_under(root_path: str, path: str) -> bool:
    if path == root_path:
        return True
    rp = root_path if root_path.endswith("/") else root_path + "/"
    return path.startswith(rp)


def _meaningful_top_level_roots(stage) -> List[str]:
    pseudo = stage.GetPseudoRoot()
    roots = []
    for child in pseudo.GetChildren():
        if not child or not child.IsValid():
            continue
        path = child.GetPath().pathString
        if not path or path == "/":
            continue
        roots.append(path)
    return roots


def _infer_scene_scope_root(stage, keep_paths: List[str]) -> Optional[str]:
    valid_keep = _valid_existing_paths(stage, keep_paths)
    if not valid_keep:
        return None

    roots = _meaningful_top_level_roots(stage)
    if not roots:
        return None

    containing_roots = []
    for r in roots:
        if all(_is_path_under(r, p) for p in valid_keep):
            containing_roots.append(r)

    if len(containing_roots) == 1:
        return containing_roots[0]

    if len(roots) == 1:
        return roots[0]

    return None


def _infer_visibility_root_from_keep_paths(stage, keep_paths: List[str]) -> Optional[str]:
    valid_paths = _valid_existing_paths(stage, keep_paths)
    if not valid_paths:
        return None

    prims = [stage.GetPrimAtPath(p) for p in valid_paths]
    prims = [p for p in prims if p and p.IsValid()]
    if not prims:
        return None

    # Build ancestor chains excluding pseudo-root
    chains = []
    for prim in prims:
        chain = []
        cur = prim
        while cur and cur.IsValid():
            path = cur.GetPath().pathString
            if path and path != "/":
                chain.append(path)
            cur = cur.GetParent()
            if not cur or not cur.IsValid():
                break
        chains.append(list(reversed(chain)))  # top-down

    # Common ancestor
    common = []
    for parts in zip(*chains):
        if len(set(parts)) != 1:
            break
        common.append(parts[0])

    if not common:
        return None

    # Start from deepest common ancestor and move upward until
    # there is an actual branching context to hide.
    for candidate in reversed(common):
        prim = stage.GetPrimAtPath(candidate)
        if not prim or not prim.IsValid():
            continue

        children = [c for c in prim.GetChildren() if c and c.IsValid()]
        if len(children) > 1:
            return candidate

    # Fallback: highest real common ancestor
    return common[0] if common else None



# Visibility/session-layer helpers

def _get_session_layer(stage):
    return stage.GetSessionLayer() if stage else None


def _clear_all_session_visibility(stage) -> None:
    """
    Directly removes every authored visibility opinion from the session layer
    so the viewport eye icon is never blocked by a leftover session opinion.
    """
    session_layer = _get_session_layer(stage)
    if session_layer is None:
        return
    paths_to_clear = []
    for spec in session_layer.rootPrims:
        _collect_specs_with_visibility(spec, paths_to_clear)
    with Usd.EditContext(stage, session_layer):
        for p in paths_to_clear:
            prim = stage.GetPrimAtPath(p)
            if prim and prim.IsValid():
                img = UsdGeom.Imageable(prim)
                if img:
                    img.GetVisibilityAttr().Clear()

def _collect_specs_with_visibility(spec, result: list) -> None:
    if "visibility" in spec.attributes:
        result.append(spec.path)
    for child in spec.nameChildren:
        _collect_specs_with_visibility(child, result)


def _get_visibility_authored_value(prim) -> Optional[str]:
    try:
        img = UsdGeom.Imageable(prim)
        if not img:
            return None
        attr = img.GetVisibilityAttr()
        if not attr:
            return None
        if attr.HasAuthoredValueOpinion():
            val = attr.Get()
            if val is None:
                return None
            return str(val)
        return None
    except Exception:
        return None

def _set_visibility(prim, value: Optional[str]) -> bool:
    try:
        img = UsdGeom.Imageable(prim)
        if not img:
            return False
        attr = img.GetVisibilityAttr()
        if value is None:
            attr.Clear()
        else:
            attr.Set(value)
        return True
    except Exception:
        return False

def _capture_visibility_snapshot(stage, paths: List[str]) -> Dict[str, Optional[str]]:
    snap: Dict[str, Optional[str]] = {}
    for p in paths:
        prim = stage.GetPrimAtPath(p)
        if not prim or not prim.IsValid():
            continue
        snap[p] = _get_visibility_authored_value(prim)
    return snap

def _apply_visibility_map(stage, vis_map: Dict[str, Optional[str]]) -> int:
    applied = 0
    session_layer = _get_session_layer(stage)
    if session_layer is None:
        return 0

    with Usd.EditContext(stage, session_layer):
        for p, value in vis_map.items():
            prim = stage.GetPrimAtPath(p)
            if not prim or not prim.IsValid():
                continue
            if _set_visibility(prim, value):
                applied += 1
    return applied



# Tree / keep-path computation

def _valid_existing_paths(stage, paths: List[str]) -> List[str]:
    out: List[str] = []
    seen = set()
    for p in paths or []:
        if not p or p in seen:
            continue
        try:
            prim = stage.GetPrimAtPath(p)
            if prim and prim.IsValid():
                out.append(p)
                seen.add(p)
        except Exception:
            pass
    return out

def _build_keep_trie(root_path: str, keep_paths: List[str]) -> Dict[str, Any]:
    trie: Dict[str, Any] = {}
    rp = root_path if root_path.endswith("/") else root_path + "/"

    def _insert(path: str):
        if path == root_path:
            return
        if not path.startswith(rp):
            return
        rel = path[len(rp):]
        segs = [s for s in rel.split("/") if s]
        node = trie
        for s in segs:
            node = node.setdefault(s, {})
        node["__leaf__"] = True

    for p in keep_paths:
        _insert(p)

    return trie

def _compute_tree_visibility_maps(
    stage,
    keep_paths: List[str],
    root_path: str = None,
    non_keep_visibility: str = "invisible",
) -> Tuple[Optional[str], List[str], Dict[str, Optional[str]], Dict[str, Optional[str]]]:

    keep_paths = _valid_existing_paths(stage, keep_paths)
    if not keep_paths:
        return "empty_keep_paths", [], {}, {}

    if root_path is None:
        root_path = _infer_visibility_root_from_keep_paths(stage, keep_paths)
    if not root_path:
        return "no_root_path", [], {}, {}

    root_prim = stage.GetPrimAtPath(root_path)
    if not root_prim or not root_prim.IsValid():
        return f"invalid_root_path: {root_path}", [], {}, {}

    offending_paths = [p for p in keep_paths if not _is_path_under_root(root_path, p)]
    if offending_paths:
        return "keep_paths_not_under_root", [], {}, {}

    trie = _build_keep_trie(root_path, keep_paths)
    if not trie and root_path not in keep_paths:
        return "keep_paths_not_under_root", [], {}, {}

    touched: List[str] = []
    new_map: Dict[str, Optional[str]] = {}

    def _touch(path: str, value: Optional[str]):
        if path not in new_map:
            touched.append(path)
        new_map[path] = value

    def _recurse(parent_prim, node: Dict[str, Any]):
        if "__leaf__" in node:
            return

        for child in parent_prim.GetChildren():
            name = child.GetName()
            cpath = child.GetPath().pathString
            if name in node:
                _touch(cpath, "inherited")
                _recurse(child, node[name])
            else:
                _touch(cpath, non_keep_visibility)

    _touch(root_path, "inherited")
    _recurse(root_prim, trie)

    prev_map = _capture_visibility_snapshot(stage, touched)
    return None, touched, prev_map, new_map
