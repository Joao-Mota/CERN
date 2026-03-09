# traverses the USD stage, extracts IDs + display fields, builds the catalog data structure (items + indexes)

from __future__ import annotations
from typing import Any, Dict, List
from ..usd.traverse import iter_prims
from ..usd.extract import (
    extract_design_instance_ids,     # now returns (design_id, instance_name_raw)
    extract_display_name,
    extract_parent_scope,
    extract_description_inst,
    extract_description_ref,
    extract_instance_name_raw,
    matches_design_instance_name,    # NEW helper from updated extract.py
    parse_dot_suffix,              # NEW helper from updated extract.py
    tokenize,
)

CATALOG_VERSION = 1


def build_catalog_from_stage(
    stage,
    build_mode: str = "loaded_only",
    index_xforms_only: bool = True
) -> Dict[str, Any]:
    """
    build_mode:
      - "loaded_only": traverse currently-loaded prims
      - "force_payloads": attempt to load payloads before traversal (can be very heavy)
    """
    if build_mode == "force_payloads":
        # WARNING: can be expensive; use intentionally.
        for prim in stage.Traverse():
            if prim.HasPayload():
                prim.Load()

    items: List[Dict[str, Any]] = []
    by_stable_id: Dict[str, List[int]] = {}
    by_design_id: Dict[str, List[int]] = {}
    by_instance_id: Dict[str, List[int]] = {}
    by_occurrence_id: Dict[str, List[int]] = {}  # NEW index for raw InstanceName (e.g. "ADD_C.2")

    skipped_no_ids = 0
    missing_design_id = 0
    missing_instance_id = 0  # counts missing "assembly instance id" (PartNumber.<n>)

    for prim in iter_prims(stage, xforms_only=index_xforms_only):
        # Updated extract.py contract:
        #   design_id = PartNumber (DesignID)
        #   inst_raw  = raw InstanceName (may be "ST....1" OR "ADD_C.2" etc.)
        design_id, inst_raw_from_pair = extract_design_instance_ids(prim)

        # Prefer the dedicated raw extractor (same data, but keeps builder robust)
        inst_raw = extract_instance_name_raw(prim) or inst_raw_from_pair

        occurrence_suffix = parse_dot_suffix(inst_raw) if inst_raw else None
        occurrence_id = inst_raw if occurrence_suffix else None

        # Require at least one ID anchor
        if not design_id and not inst_raw:
            skipped_no_ids += 1
            continue

        if not design_id:
            missing_design_id += 1

        # True assembly instance id exists only when InstanceName is "<design_id>.<suffix>"
        inst_suffix = matches_design_instance_name(design_id, inst_raw)
        full_instance_id = f"{design_id}.{inst_suffix}" if (design_id and inst_suffix) else None

        if not full_instance_id:
            missing_instance_id += 1

        # "stable_id" should NOT be "design_id + '.' + child local name" (e.g. ADD_C.2).
        # Use:
        #   - instance-level when we have a true assembly instance id
        #   - otherwise design-level (PartNumber)
        #   - last resort: raw InstanceName if design_id is missing
        stable_id = full_instance_id or design_id or inst_raw

        display_name = extract_display_name(prim) or prim.GetName()
        description_inst = extract_description_inst(prim)
        description_ref = extract_description_ref(prim)

        # Structural hierarchy anchor (path-based). Keep it lightweight.
        parent_path = extract_parent_scope(prim)

        prim_path = str(prim.GetPath())

        entry = {
            # Unique handle for actual selection/ops
            "uid": prim_path,

            # Semantic/grouping key (may map to multiple prims)
            "stable_id": stable_id,

            # Prim's own identity fields
            "design_id": design_id,
            "instance_id": full_instance_id,     # only when InstanceName matches "<design_id>.<n>"
            "instance_name_raw": inst_raw,       # always store raw for traceability

            "occurrence_id": occurrence_id,
            "occurrence_suffix": occurrence_suffix,

            # UI/search fields
            "display_name": display_name,
            "description_inst": description_inst,
            "description_ref": description_ref,

            # Structure
            "prim_path": prim_path,
            "parent_path": parent_path,

            # Text search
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
        "build_mode": build_mode,
        "index_xforms_only": bool(index_xforms_only),

        # Debug / reporting stats
        "stats": {
            "items_indexed": len(items),
            "skipped_no_ids": skipped_no_ids,
            "missing_design_id": missing_design_id,
            # This is "missing assembly instance id" (no PartNumber.<n> match)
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
