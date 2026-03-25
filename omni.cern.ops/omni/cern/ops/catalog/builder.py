from __future__ import annotations
from typing import Any, Dict, List
from .extract import (
    extract_plm_fields,
    extract_layout_fields,
    extract_parent_scope,
    tokenize,
    iter_prims,
)

CATALOG_VERSION = 4


def build_catalog_from_stage(
    stage,
    index_xforms_only: bool = True
) -> Dict[str, Any]:

    items: List[Dict[str, Any]] = []
    by_document_number: Dict[str, List[int]] = {}

    skipped_no_ids = 0

    for prim in iter_prims(stage, xforms_only=index_xforms_only):
        plm = extract_plm_fields(prim)
        layout = extract_layout_fields(prim)    
        item_number = plm["plm_item_number"]

        prim_path = str(prim.GetPath())
        parent_path = extract_parent_scope(prim)

        prim_type_name = str(prim.GetTypeName()) if prim.GetTypeName() else None

        search_text = _join_search_parts(
            plm["plm_description"],
            prim.GetName(),
            plm["plm_item_number"],
            plm["plm_drawing_ref"],
            plm["plm_id"],
            layout.get("layout_name"),
            layout.get("layout_doc_number"),
            layout.get("layout_type_name"),
            layout.get("layout_machine"),
            layout.get("layout_description"),
            layout.get("element_description"),
            layout.get("element_layout_name"),
            layout.get("element_layout_type_name"),
            layout.get("element_machine"),
        )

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
            "tokens": tokenize(search_text),
            **layout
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

def _join_search_parts(*parts: Any) -> str:
    return " ".join(str(p).strip() for p in parts if p is not None and str(p).strip())
