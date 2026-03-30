from __future__ import annotations
from typing import Any, Dict, List
import re
from .extract import (
    extract_plm_fields,
    extract_layout_fields,
    extract_parent_scope,
    tokenize,
    iter_prims,
)

CATALOG_VERSION = 7


def build_catalog_from_stage(
    stage,
    index_xforms_only: bool = True
) -> Dict[str, Any]:

    items: List[Dict[str, Any]] = []
    by_document_number: Dict[str, List[int]] = {}

    skipped_no_ids = 0

    for prim in iter_prims(stage, xforms_only=index_xforms_only):
        # Skip nodes with no document_number and definition starting with "ST" followed by a digit
        definition = prim.GetName()
        if re.match(r"^ST\d", definition) and not prim.GetAttribute("document_number"):
            continue  # Skip this node

        # Check if the Xform node has no document_number and no children (or no PLM data)
        # If it has PLM data, we include it, even if it has no children
        plm = extract_plm_fields(prim)
        if prim.GetTypeName() == "Xform" and not prim.GetChildren() and not plm.get("plm_id"):
            continue  # Skip this Xform node with no PLM data and no children

        # Extract PLM and layout fields
        layout = extract_layout_fields(prim)    
        item_number = plm.get("plm_item_number")

        prim_path = str(prim.GetPath())
        parent_path = extract_parent_scope(prim)

        prim_type_name = str(prim.GetTypeName()) if prim.GetTypeName() else None

        search_text = _join_search_parts(
            plm.get("plm_description", ""),
            prim.GetName(),
            plm.get("plm_item_number", ""),
            plm.get("plm_drawing_ref", ""),
            plm.get("plm_id", ""),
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
            "type": plm.get("plm_classification") or prim_type_name,
            "document_number": item_number,
            "version": plm.get("plm_revision"),
            "definition": plm.get("plm_description") or prim.GetName(),
            "cern_drawing_reference": plm.get("plm_drawing_ref"),
            "state": plm.get("plm_state"),
            "material": plm.get("plm_material"),
            "plm_id": plm.get("plm_id"),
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
