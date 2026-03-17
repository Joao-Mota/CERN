from __future__ import annotations
from typing import Any, Dict, List
from .extract import (
    extract_plm_fields,
    extract_parent_scope,
    tokenize,
    iter_prims,
)

CATALOG_VERSION = 3


def build_catalog_from_stage(
    stage,
    index_xforms_only: bool = True
) -> Dict[str, Any]:

    items: List[Dict[str, Any]] = []
    by_document_number: Dict[str, List[int]] = {}

    skipped_no_ids = 0

    for prim in iter_prims(stage, xforms_only=index_xforms_only):
        plm = extract_plm_fields(prim)
        item_number = plm["plm_item_number"]

        prim_path = str(prim.GetPath())
        parent_path = extract_parent_scope(prim)

        description = plm["plm_description"] or prim.GetName()
        prim_type_name = str(prim.GetTypeName()) if prim.GetTypeName() else None

        entry = {
            "type": plm["plm_classification"] or prim_type_name,
            "document_number": item_number,
            "version": plm["plm_revision"],
            "definition": plm["plm_description"] or prim.GetName(),
            "cern_drawing_reference": plm["plm_drawing_ref"],
            "state": plm["plm_state"],
            "material": plm["plm_material"],
            "plm_id": plm["plm_id"],
            "prim_path": prim_path,
            "parent_path": parent_path,
            "tokens": tokenize(description),
        }

        idx = len(items)
        items.append(entry)

        if item_number:
            by_document_number.setdefault(item_number, []).append(idx)
        else:
            skipped_no_ids += 1

    root = stage.GetRootLayer()
    meta = {
        "catalog_version": CATALOG_VERSION,
        "built_at": _iso_now(),
        "usd_root_identifier": root.identifier or "",
        "index_xforms_only": bool(index_xforms_only),
        "stats": {
            "items_indexed": len(items),
            "skipped_no_ids": skipped_no_ids,
            "unique_item_numbers": len(by_document_number),
        }
    }

    return {
        "meta": meta,
        "items": items,
        "index": {
            "by_document_number": by_document_number,
        },
    }


def _iso_now() -> str:
    import datetime
    return datetime.datetime.utcnow().replace(microsecond=0).isoformat() + "Z"
