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

CATALOG_VERSION = 11

_NOISE_TOKENS = {
    "unknown",
    "catpart",
    "catproduct",
    "product",
    "part",
    "modele",
    "detaille",
    "copy",
    "reva",
    "zsb",
}


def build_catalog_from_stage(
    stage,
    index_xforms_only: bool = True
) -> Dict[str, Any]:

    items: List[Dict[str, Any]] = []

    by_document_number: Dict[str, List[int]] = {}
    by_plm_id: Dict[str, List[int]] = {}
    by_layout_doc_number: Dict[str, List[int]] = {}
    by_layout_name_exact: Dict[str, List[int]] = {}
    by_element_layout_name_exact: Dict[str, List[int]] = {}
    by_region_fullname_exact: Dict[str, List[int]] = {}
    by_region_cell_exact: Dict[str, List[int]] = {}
    by_region_floor_exact: Dict[str, List[int]] = {}
    by_region_side_exact: Dict[str, List[int]] = {}
    by_region_ip_exact: Dict[str, List[int]] = {}

    token_to_id: Dict[str, int] = {}
    postings_sets: Dict[int, set[int]] = {}
    item_token_ids: List[List[int]] = []
    item_group_labels: List[str] = []
    item_depths: List[int] = []

    skipped_no_ids = 0

    for prim in iter_prims(stage, xforms_only=index_xforms_only):
        definition = prim.GetName()

        plm = extract_plm_fields(prim)

        layout = extract_layout_fields(prim)
        layout = _drop_empty_fields(layout)

        item_number = plm.get("plm_item_number")
        prim_path = str(prim.GetPath())
        parent_path = extract_parent_scope(prim)
        prim_type_name = str(prim.GetTypeName()) if prim.GetTypeName() else None

        entry = _drop_empty_fields({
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
            **layout,
        })

        idx = len(items)
        items.append(entry)

        if item_number:
            for key in {
                item_number,
                _norm_text_token(item_number),
                str(item_number).upper(),
                str(item_number).lower(),
            }:
                by_document_number.setdefault(key, []).append(idx)
        else:
            skipped_no_ids += 1

        plm_id = entry.get("plm_id")
        if plm_id:
            for key in {
                plm_id,
                _norm_text_token(plm_id),
                str(plm_id).upper(),
                str(plm_id).lower(),
            }:
                by_plm_id.setdefault(key, []).append(idx)

        layout_doc_number = entry.get("layout_doc_number")
        if layout_doc_number:
            for key in {
                layout_doc_number,
                _norm_text_token(layout_doc_number),
                str(layout_doc_number).upper(),
                str(layout_doc_number).lower(),
            }:
                by_layout_doc_number.setdefault(key, []).append(idx)

        layout_name_exact = _norm_text_token(entry.get("layout_name") or "")
        if layout_name_exact:
            by_layout_name_exact.setdefault(layout_name_exact, []).append(idx)

        element_layout_name_exact = _norm_text_token(entry.get("element_layout_name") or "")
        if element_layout_name_exact:
            by_element_layout_name_exact.setdefault(element_layout_name_exact, []).append(idx)

        region_fullname_exact = _norm_text_token(entry.get("region_fullname") or "")
        if region_fullname_exact:
            by_region_fullname_exact.setdefault(region_fullname_exact, []).append(idx)

        region_cell_exact = _norm_text_token(entry.get("region_cell") or "")
        if region_cell_exact:
            by_region_cell_exact.setdefault(region_cell_exact, []).append(idx)

        region_floor_exact = _norm_text_token(entry.get("region_floor") or "")
        if region_floor_exact:
            by_region_floor_exact.setdefault(region_floor_exact, []).append(idx)

        region_side_exact = _norm_text_token(entry.get("region_side") or "")
        if region_side_exact:
            by_region_side_exact.setdefault(region_side_exact, []).append(idx)

        region_ip_exact = _norm_text_token(entry.get("region_ip") or "")
        if region_ip_exact:
            by_region_ip_exact.setdefault(region_ip_exact, []).append(idx)

        norm_tokens = _build_search_tokens(entry)

        token_ids: List[int] = []
        for tok in norm_tokens:
            tok_id = token_to_id.setdefault(tok, len(token_to_id))
            token_ids.append(tok_id)
            postings_sets.setdefault(tok_id, set()).add(idx)

        item_token_ids.append(token_ids)
        item_group_labels.append(_stable_group_label(entry))
        item_depths.append(prim_path.count("/"))

    postings = {
        str(tok_id): sorted(item_ids)
        for tok_id, item_ids in postings_sets.items()
    }
    df = {
        str(tok_id): len(item_ids)
        for tok_id, item_ids in postings_sets.items()
    }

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
            "unique_plm_ids": len(by_plm_id),
            "unique_layout_doc_numbers": len(by_layout_doc_number),
            "unique_region_fullnames": len(by_region_fullname_exact),
            "unique_region_cells": len(by_region_cell_exact),
            "unique_region_floors": len(by_region_floor_exact),
            "unique_region_sides": len(by_region_side_exact),
            "unique_region_ips": len(by_region_ip_exact),
            "unique_tokens": len(token_to_id),
        },
    }

    return {
        "meta": meta,
        "items": items,
        "index": {
            "by_document_number": by_document_number,
            "by_plm_id": by_plm_id,
            "by_layout_doc_number": by_layout_doc_number,
            "by_layout_name_exact": by_layout_name_exact,
            "by_element_layout_name_exact": by_element_layout_name_exact,
            "by_region_fullname_exact": by_region_fullname_exact,
            "by_region_cell_exact": by_region_cell_exact,
            "by_region_floor_exact": by_region_floor_exact,
            "by_region_side_exact": by_region_side_exact,
            "by_region_ip_exact": by_region_ip_exact,
        },
        "search_index": {
            "token_to_id": token_to_id,
            "postings": postings,
            "df": df,
            "item_token_ids": item_token_ids,
            "item_group_labels": item_group_labels,
            "item_depths": item_depths,
        },
    }


def _iso_now() -> str:
    import datetime
    return datetime.datetime.utcnow().replace(microsecond=0).isoformat() + "Z"


def _norm_text_token(s: str) -> str:
    return " ".join((s or "").lower().replace("-", " ").replace("_", " ").split())


def _drop_empty_fields(d: Dict[str, Any]) -> Dict[str, Any]:
    return {
        k: v for k, v in d.items()
        if v is not None and v != ""
    }


def _stable_group_label(entry: Dict[str, Any]) -> str:
    value = (
        entry.get("definition")
        or entry.get("layout_name")
        or entry.get("element_layout_name")
        or entry.get("document_number")
        or entry.get("layout_doc_number")
        or entry.get("plm_id")
        or "Unnamed"
    )
    return str(value)


def _build_search_tokens(entry: Dict[str, Any]) -> List[str]:
    parts = [
        entry.get("document_number", ""),
        entry.get("definition", ""),
        entry.get("cern_drawing_reference", ""),
        entry.get("plm_id", ""),
        entry.get("layout_name", ""),
        entry.get("layout_doc_number", ""),
        entry.get("layout_type_name", ""),
        entry.get("layout_machine", ""),
        entry.get("layout_description", ""),
        entry.get("layout_detail_description", ""),
        entry.get("element_description", ""),
        entry.get("element_layout_name", ""),
        entry.get("element_layout_type_name", ""),
        entry.get("element_machine", ""),

        entry.get("region_fullname", ""),
        entry.get("region_cell", ""),
        entry.get("region_floor", ""),
        entry.get("region_side", ""),
        entry.get("region_ip", ""),
    ]

    raw = " ".join(str(p).strip() for p in parts if p is not None and str(p).strip())
    raw_tokens = tokenize(raw)

    filtered = []
    seen = set()

    for tok in raw_tokens:
        norm = _norm_text_token(tok)
        if not norm:
            continue
        if not _is_useful_token(norm):
            continue
        if norm not in seen:
            seen.add(norm)
            filtered.append(norm)

    return filtered


def _is_useful_token(tok: str) -> bool:
    if not tok:
        return False

    if tok in _NOISE_TOKENS:
        return False

    if re.fullmatch(r"\d+", tok):
        return False

    if len(tok) == 1:
        return False

    if re.fullmatch(r"cad\d+", tok):
        return False

    if tok.startswith("cat") and len(tok) <= 12:
        return False

    if re.fullmatch(r"st\d+", tok):
        return True

    if re.fullmatch(r"[a-z]{3,}", tok):
        return True

    if re.fullmatch(r"[a-z]+\d+[a-z0-9.]*", tok):
        return True

    if re.fullmatch(r"\d+[a-z]+[a-z0-9.]*", tok):
        return True

    if re.fullmatch(r"[a-z0-9.]+", tok) and any(c.isalpha() for c in tok) and len(tok) >= 3:
        return True

    return False
