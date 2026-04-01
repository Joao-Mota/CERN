from __future__ import annotations

import os
import carb.settings
from typing import Any, Dict, Optional

from .catalog.builder import build_catalog_from_stage
from .catalog.io import load_catalog_json, save_catalog_json
from .state import get_state, CATALOG_STATUS_CHANGED, emit
from .paths import current_catalog_path, snapshot_catalog_path

SETTINGS_PREFIX = "/persistent/exts/omni.cern.ops"

_CATALOG_CACHE: Dict[str, Any] = {
    "path": None,
    "data": None,
}

_SEARCH_INDEX_CACHE: Dict[str, Any] = {
    "catalog_path": None,
    "index": None,
}

# Keep only if truly used after the split; otherwise delete later.
_SEARCH_RESULT_CACHE: Dict[str, Any] = {}


def get_stage():
    import omni.usd

    ctx = omni.usd.get_context()
    return ctx.get_stage() if ctx else None


def clear_catalog_cache() -> None:
    _CATALOG_CACHE.update({"path": None, "data": None})
    _SEARCH_INDEX_CACHE.update({"catalog_path": None, "index": None})
    _SEARCH_RESULT_CACHE.clear()


def get_catalog_status() -> Dict[str, Any]:
    stage = get_stage()
    if stage is None:
        return {"loaded": False, "reason": "no_stage"}

    path = current_catalog_path(stage)
    if not os.path.exists(path):
        return {"loaded": False, "path": path, "reason": "missing"}

    try:
        _ = load_catalog_json(path)
        return {"loaded": True, "path": path, "reason": "ok"}
    except Exception as e:
        return {"loaded": False, "path": path, "reason": f"error: {e}"}


def load_catalog_for_stage() -> Optional[Dict[str, Any]]:
    stage = get_stage()
    if stage is None:
        return None

    path = current_catalog_path(stage)
    if _CATALOG_CACHE.get("data") is not None and _CATALOG_CACHE.get("path") == path:
        return _CATALOG_CACHE.get("data")

    if not os.path.exists(path):
        return None

    try:
        data = load_catalog_json(path)
        _CATALOG_CACHE.update({"path": path, "data": data})
        return data
    except Exception:
        return None


def rebuild_catalog_for_stage(build_mode: Optional[str] = None) -> Dict[str, Any]:
    stage = get_stage()
    if stage is None:
        raise RuntimeError("No USD stage loaded.")

    s = carb.settings.get_settings()
    enabled = s.get(f"{SETTINGS_PREFIX}/catalog/enabled")
    if enabled is False:
        raise RuntimeError("Catalog is disabled via settings.")

    index_xforms_only = bool(s.get(f"{SETTINGS_PREFIX}/catalog/index_xforms_only"))

    catalog = build_catalog_from_stage(
        stage=stage,
        index_xforms_only=index_xforms_only,
    )

    current_path = current_catalog_path(stage)
    save_catalog_json(f"{current_path}.tmp", catalog)
    os.replace(f"{current_path}.tmp", current_path)

    snap_path = snapshot_catalog_path(stage)
    try:
        save_catalog_json(snap_path, catalog)
    except Exception as e:
        print(f"[omni.cern.ops] Warning: failed to save snapshot catalog: {e}")

    _CATALOG_CACHE.update({"path": current_path, "data": catalog})
    _SEARCH_INDEX_CACHE.clear()
    _SEARCH_RESULT_CACHE.clear()

    print(f"[omni.cern.ops] Catalog saved (current):  {current_path}")
    print(f"[omni.cern.ops] Catalog saved (snapshot): {snap_path}")
    print(f"[omni.cern.ops] Items indexed: {len(catalog.get('items', []))}")

    return catalog


def refresh_catalog_state(emit_event: bool = True) -> Dict[str, Any]:
    stage = get_stage()
    st = get_catalog_status()
    cat = load_catalog_for_stage()

    s = get_state()
    s.stage_id = stage.GetRootLayer().identifier if stage else None
    s.catalog_status = st
    s.catalog = cat

    if emit_event:
        emit(
            CATALOG_STATUS_CHANGED,
            {"status": st, "has_catalog": bool(cat), "stage_id": s.stage_id},
        )

    return st


def get_search_index_cache() -> Dict[str, Any]:
    return _SEARCH_INDEX_CACHE


def get_search_result_cache() -> Dict[str, Any]:
    return _SEARCH_RESULT_CACHE
