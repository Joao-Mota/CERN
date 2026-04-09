from __future__ import annotations

import re
import time
from typing import Any, Dict, List

from .catalog_service import load_catalog_for_stage
from .search_service import search_text

_ST_DOCUMENT_RE = re.compile(r"\bST\d+(?:_\d+)?\b", re.IGNORECASE)


def resolve_document_number(document_number: str) -> Dict[str, Any]:
    cat = load_catalog_for_stage()
    if not cat:
        return {
            "ok": False,
            "error": "no_catalog",
            "document_number": document_number,
            "count": 0,
            "prim_paths": [],
        }

    idxs = cat.get("index", {}).get("by_document_number", {}).get(document_number, [])
    raw_paths = [cat["items"][i].get("prim_path") for i in idxs]
    prim_paths = [p for p in raw_paths if p and isinstance(p, str) and p.strip()]

    print("[resolve_document_number] input:", document_number)
    print("[resolve_document_number] by_document_number keys sample:", list(cat.get("index", {}).get("by_document_number", {}).keys())[:10])
    print("[resolve_document_number] matched idxs:", idxs)
    print("[resolve_document_number] raw_paths:", raw_paths)
    print("[resolve_document_number] valid prim_paths:", prim_paths)

    not_in_scene = len(idxs) > 0 and len(prim_paths) == 0

    return {
        "ok": True,
        "resolver": "document_number",
        "query_value": document_number,
        "count": len(prim_paths),
        "prim_paths": prim_paths,
        "affected_paths": prim_paths,
        "requires_clarification": False,
        "can_select": len(prim_paths) > 0,
        "recommended_action": "select_resolved_paths" if prim_paths else "report_not_found",
        "undo_hint": "Selection is non-destructive." if prim_paths else "",
        "warnings": (
            [f"'{document_number}' is in the catalog but has no scene path — it may not be loaded in the current stage."]
            if not_in_scene else []
        ),
    }


def _coerce_keep_paths_to_real_prim_paths(keep_paths) -> List[str]:
    if isinstance(keep_paths, str):
        keep_paths = [keep_paths]
    elif keep_paths is None:
        keep_paths = []

    resolved: List[str] = []

    for value in keep_paths:
        if not isinstance(value, str):
            continue

        candidate = value.strip().strip('"').strip("'")
        if not candidate:
            continue

        if candidate.startswith("/"):
            resolved.append(candidate)
            continue

        r = resolve_targets(candidate, max_results=None)
        resolved.extend(r.get("affected_paths", []))

    out = []
    seen = set()
    for p in resolved:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def resolve_targets(
    query: str,
    max_results: int | None = None,
    action_intent: str | None = None,
) -> Dict[str, Any]:
    t0 = time.perf_counter()
    print(f"[TIMING] resolve_targets:start query={query!r} action_intent={action_intent!r}")

    query = (query or "").strip()
    if not query:
        return {
            "ok": False,
            "error": "empty_query",
            "affected_paths": [],
            "results": [],
            "candidate_groups": [],
            "requires_clarification": False,
            "recommended_action": "none",
        }

    m = _ST_DOCUMENT_RE.search(query)
    if m:
        document_number = m.group(0)
        r = resolve_document_number(document_number)
        print(f"[TIMING] resolve_targets:document_number branch took {time.perf_counter() - t0:.3f}s")
        return {
            "ok": r.get("ok", False),
            "query": query,
            "resolution_mode": "document_number",
            "affected_paths": r.get("prim_paths", []),
            "results": [],
            "candidate_groups": [],
            "requires_clarification": False,
            "recommended_action": "select_or_apply" if r.get("prim_paths") else "none",
            "warnings": r.get("warnings") or (
                [] if r.get("prim_paths") else [f"No matches found for document number {document_number}."]
            ),
        }

    t_search = time.perf_counter()
    r = search_text(query, max_results=max_results, action_intent=action_intent)
    print(f"[TIMING] resolve_targets:search_text took {time.perf_counter() - t_search:.3f}s")

    print("[resolve_targets]", {
        "query": query,
        "classification": r.get("classification"),
        "requires_clarification": r.get("requires_clarification"),
        "clarification_text": r.get("clarification_text"),
        "recommended_action": r.get("recommended_action"),
        "count": len(r.get("affected_paths", [])),
    })

    return {
        "ok": r.get("ok", False),
        "query": query,
        "resolution_mode": "semantic_search",
        "affected_paths": r.get("affected_paths", []),
        "results": r.get("results", []),
        "candidate_groups": r.get("candidate_groups", []),
        "requires_clarification": r.get("requires_clarification", False),
        "clarification_prompt": r.get("clarification_prompt"),
        "clarification_text": r.get("clarification_text"),
        "suggestion": r.get("suggestion"),
        "classification": r.get("classification"),
        "broad_query": r.get("broad_query", False),
        "narrowing_hints": r.get("narrowing_hints", []),
        "recommended_action": r.get("recommended_action", "none"),
        "match_count": r.get("match_count", len(r.get("affected_paths", []))),
        "broad_scope": r.get("broad_scope"),
        "safe_to_apply": bool(r.get("safe_to_apply", False)),
        "warnings": [] if r.get("affected_paths") else [f"No matches found for '{query}'."],
    }
