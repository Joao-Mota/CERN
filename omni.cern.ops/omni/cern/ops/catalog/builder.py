from __future__ import annotations
from typing import Any, Dict, List
from .extract import (
    extract_design_instance_ids,  
    extract_display_name,
    extract_parent_scope,
    extract_description_inst,
    extract_description_ref,
    extract_instance_name_raw,
    matches_design_instance_name,    
    parse_dot_suffix,              
    tokenize,
    iter_prims
)

CATALOG_VERSION = 1

def build_catalog_from_stage(
    stage,
    index_xforms_only: bool = True
) -> Dict[str, Any]:

    items: List[Dict[str, Any]] = []
    by_stable_id: Dict[str, List[int]] = {}
    by_design_id: Dict[str, List[int]] = {}
    by_instance_id: Dict[str, List[int]] = {}
    by_occurrence_id: Dict[str, List[int]] = {} 

    skipped_no_ids = 0
    missing_design_id = 0
    missing_instance_id = 0 

    for prim in iter_prims(stage, xforms_only=index_xforms_only):
        design_id, inst_raw_from_pair = extract_design_instance_ids(prim)

        inst_raw = extract_instance_name_raw(prim) or inst_raw_from_pair

        occurrence_suffix = parse_dot_suffix(inst_raw) if inst_raw else None
        occurrence_id = inst_raw if occurrence_suffix else None

        if not design_id and not inst_raw:
            skipped_no_ids += 1
            continue

        if not design_id:
            missing_design_id += 1

        inst_suffix = matches_design_instance_name(design_id, inst_raw)
        full_instance_id = f"{design_id}.{inst_suffix}" if (design_id and inst_suffix) else None

        if not full_instance_id:
            missing_instance_id += 1

        stable_id = full_instance_id or design_id or inst_raw

        display_name = extract_display_name(prim) or prim.GetName()
        description_inst = extract_description_inst(prim)
        description_ref = extract_description_ref(prim)

        parent_path = extract_parent_scope(prim)

        prim_path = str(prim.GetPath())

        entry = {
            "uid": prim_path,
            "stable_id": stable_id,
            "design_id": design_id,
            "instance_id": full_instance_id,    
            "instance_name_raw": inst_raw,      
            "occurrence_id": occurrence_id,
            "occurrence_suffix": occurrence_suffix,
            "display_name": display_name,
            "description_inst": description_inst,
            "description_ref": description_ref,
            "prim_path": prim_path,
            "parent_path": parent_path,
            "tokens": tokenize(display_name),
        }

        idx = len(items)
        items.append(entry)

        by_stable_id.setdefault(stable_id, []).append(idx)
        if design_id:
            by_design_id.setdefault(design_id, []).append(idx)

        if full_instance_id:
            by_instance_id.setdefault(full_instance_id, []).append(idx)

        if occurrence_id:
            by_occurrence_id.setdefault(occurrence_id, []).append(idx)

    root = stage.GetRootLayer()
    meta = {
        "catalog_version": CATALOG_VERSION,
        "built_at": _iso_now(),
        "usd_root_identifier": root.identifier or "",
        "index_xforms_only": bool(index_xforms_only),

        "stats": {
            "items_indexed": len(items),
            "skipped_no_ids": skipped_no_ids,
            "missing_design_id": missing_design_id,
            "missing_instance_id": missing_instance_id,
            "unique_stable_ids": len(by_stable_id),
            "unique_design_ids": len(by_design_id),
            "unique_instance_ids": len(by_instance_id),
            "unique_occurrence_ids": len(by_occurrence_id),
        }
    }

    return {
        "meta": meta,
        "items": items,
        "index": {
            "by_stable_id": by_stable_id,
            "by_design_id": by_design_id,
            "by_instance_id": by_instance_id,
            "by_occurrence_id": by_occurrence_id,
        },
    }


def _iso_now() -> str:
    import datetime
    return datetime.datetime.utcnow().replace(microsecond=0).isoformat() + "Z"
