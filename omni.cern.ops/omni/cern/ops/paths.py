from __future__ import annotations
import os
import hashlib
from datetime import datetime
from typing import Optional
import carb.settings
import carb.tokens

SETTINGS_PREFIX = "/omni/cern/ops"

def _safe_scene_name(name: str) -> str:
    out = []
    for ch in name:
        if ch.isalnum() or ch in ("_", "-"):
            out.append(ch)
        else:
            out.append("_")
    return "".join(out).strip("_") or "stage"

def is_writable_dir(path: str) -> bool:
    try:
        os.makedirs(path, exist_ok=True)
        test = os.path.join(path, ".write_test")
        with open(test, "w", encoding="utf-8") as f:
            f.write("ok")
        os.remove(test)
        return True
    except Exception:
        return False

def stage_local_folder(stage) -> Optional[str]:
    if stage is None:
        return None

    root = stage.GetRootLayer()

    real = getattr(root, "realPath", "") or ""
    if real and os.path.isabs(real) and os.path.exists(real):
        return os.path.dirname(real)

    ident = root.identifier or ""
    if ident and os.path.isabs(ident) and os.path.exists(ident):
        return os.path.dirname(ident)

    return None

def stage_hash(stage) -> str:
    if stage is None:
        return "no_stage"
    root = stage.GetRootLayer()
    ident = (root.identifier or "stage").encode("utf-8", errors="ignore")
    return hashlib.sha1(ident).hexdigest()[:12]

def resolve_catalog_dir_for_stage(stage) -> str:
    s = carb.settings.get_settings()
    mode = s.get(f"{SETTINGS_PREFIX}/catalog/dir_mode") or "next_to_stage"
    fallback_tpl = s.get(f"{SETTINGS_PREFIX}/catalog/dir_fallback") or "${app_data}/cern/catalogs"
    fallback_base = carb.tokens.get_tokens_interface().resolve(str(fallback_tpl))

    if mode == "next_to_stage":
        folder = stage_local_folder(stage)
        if folder:
            local_dir = os.path.join(folder, "catalogs")
            if is_writable_dir(local_dir):
                return local_dir

        fb = os.path.join(fallback_base, stage_hash(stage))
        os.makedirs(fb, exist_ok=True)
        return fb

    fb = os.path.join(fallback_base, stage_hash(stage))
    os.makedirs(fb, exist_ok=True)
    return fb


def scene_base_name(stage) -> str:
    root = stage.GetRootLayer()
    ident = root.identifier or "stage"
    base = os.path.basename(ident)
    scene_name, _ext = os.path.splitext(base)
    return _safe_scene_name(scene_name or "stage")

def current_catalog_path(stage) -> str:
    name = scene_base_name(stage)
    catalog_dir = resolve_catalog_dir_for_stage(stage)
    return os.path.join(catalog_dir, f"{name}.catalog.json")

def snapshot_catalog_path(stage) -> str:
    name = scene_base_name(stage)
    ts = datetime.now().strftime("%d-%m-%Y_%H-%M")
    catalog_dir = resolve_catalog_dir_for_stage(stage)
    snapshots_dir = os.path.join(catalog_dir, "snapshots")
    os.makedirs(snapshots_dir, exist_ok=True)
    return os.path.join(snapshots_dir, f"{name} ({ts}).catalog.json")

def current_worksets_path(stage) -> str:
    name = scene_base_name(stage)
    catalog_dir = resolve_catalog_dir_for_stage(stage)
    return os.path.join(catalog_dir, f"{name}.worksets.json")

def get_default_root_path(stage) -> str | None:
    if stage is None:
        return None

    candidates = []
    for prim in stage.GetPseudoRoot().GetChildren():
        if not prim.IsValid() or not prim.IsActive() or not prim.IsDefined():
            continue
        candidates.append(prim.GetPath().pathString)

    if not candidates:
        return None

    if "/Root/World" in candidates:
        return "/Root/World"
    if "/World" in candidates:
        return "/World"
    if "/Root" in candidates:
        return "/Root"

    return candidates[0]
