from __future__ import annotations

from typing import List

import omni.usd


def get_current_selection_paths() -> List[str]:
    ctx = omni.usd.get_context()
    stage = ctx.get_stage() if ctx else None
    if stage is None or ctx is None:
        return []

    try:
        selection = ctx.get_selection()
        if selection is None:
            return []
        raw_paths = selection.get_selected_prim_paths() or []
    except Exception:
        return []

    valid: List[str] = []
    for path in raw_paths:
        try:
            prim = stage.GetPrimAtPath(path)
            if prim and prim.IsValid():
                valid.append(path)
        except Exception:
            pass
    return valid


def get_current_selection_parent_paths() -> List[str]:
    ctx = omni.usd.get_context()
    stage = ctx.get_stage() if ctx else None
    if stage is None or ctx is None:
        return []

    selected_paths = get_current_selection_paths()
    if not selected_paths:
        return []

    parent_paths: List[str] = []
    seen = set()

    for path in selected_paths:
        try:
            prim = stage.GetPrimAtPath(path)
            if not prim or not prim.IsValid():
                continue

            parent = prim.GetParent()
            if not parent or not parent.IsValid():
                continue

            parent_path = str(parent.GetPath())
            if not parent_path or parent_path == "/":
                continue

            if parent_path not in seen:
                seen.add(parent_path)
                parent_paths.append(parent_path)
        except Exception:
            pass

    return parent_paths
