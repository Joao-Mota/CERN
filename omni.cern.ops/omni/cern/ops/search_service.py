from __future__ import annotations

import difflib
import time
from typing import Any, Dict, List, Optional

from .catalog.extract import tokenize
from .catalog_service import load_catalog_for_stage

SEARCHABLE_TEXT_FIELDS = [
    "document_number",
    "definition",
    "cern_drawing_reference",
    "plm_id",
    "layout_name",
    "layout_doc_number",
    "layout_type_name",
    "layout_machine",
    "layout_description",
    "layout_detail_description",
    "element_description",
    "element_layout_name",
    "element_layout_type_name",
    "element_machine",
    "region_fullname",
    "region_cell",
    "region_floor",
    "region_side",
    "region_ip",
]

FIELD_WEIGHTS = {
    "document_number": 8.0,
    "plm_id": 8.0,
    "layout_doc_number": 7.0,
    "definition": 5.0,
    "layout_name": 4.5,
    "element_layout_name": 4.5,
    "cern_drawing_reference": 3.5,
    "layout_type_name": 2.5,
    "element_layout_type_name": 2.5,
    "layout_machine": 2.5,
    "element_machine": 2.5,
    "layout_description": 2.0,
    "layout_detail_description": 2.0,
    "element_description": 2.0,
    "region_fullname": 5.0,
    "region_ip": 4.5,
    "region_cell": 4.0,
    "region_floor": 3.0,
    "region_side": 2.5,
}

_SEARCH_INDEX_CACHE = {}


def _catalog_cache_key(cat: Dict[str, Any]) -> str:
    meta = cat.get("meta", {})
    return "|".join([
        str(meta.get("usd_root_identifier", "")),
        str(meta.get("built_at", "")),
        str(meta.get("catalog_version", "")),
        str(len(cat.get("items", []))),
    ])


def _build_search_index(cat: Dict[str, Any]) -> Dict[str, Any]:
    if cat.get("search_index"):
        return _hydrate_search_index(cat)
    return _build_legacy_search_index(cat)


def _hydrate_search_index(cat: Dict[str, Any]) -> Dict[str, Any]:
    items = cat.get("items", [])
    search = cat.get("search_index", {})
    exact_indexes = cat.get("index", {})

    item_search_texts: List[Dict[str, str]] = []
    for item in items:
        item_search_texts.append({
            field: _norm_text(str(item.get(field) or ""))
            for field in SEARCHABLE_TEXT_FIELDS
        })

    token_to_id = {
        str(tok): int(tok_id)
        for tok, tok_id in (search.get("token_to_id") or {}).items()
    }
    id_to_token = {tok_id: tok for tok, tok_id in token_to_id.items()}

    postings = {
        int(tok_id): set(item_ids)
        for tok_id, item_ids in (search.get("postings") or {}).items()
    }

    df = {
        int(tok_id): int(freq)
        for tok_id, freq in (search.get("df") or {}).items()
    }

    item_token_ids = [
        [int(tok_id) for tok_id in token_ids]
        for token_ids in (search.get("item_token_ids") or [])
    ]
    item_group_labels = list(search.get("item_group_labels") or [])
    item_depths = list(search.get("item_depths") or [])

    return {
        "raw_items": items,
        "token_to_id": token_to_id,
        "id_to_token": id_to_token,
        "postings": postings,
        "df": df,
        "item_token_ids": item_token_ids,
        "item_group_labels": item_group_labels,
        "item_depths": item_depths,
        "exact_indexes": exact_indexes,
        "item_search_texts": item_search_texts,
    }


def _build_legacy_search_index(cat: Dict[str, Any]) -> Dict[str, Any]:
    items = cat.get("items", [])
    token_to_id: Dict[str, int] = {}
    postings: Dict[int, set[int]] = {}
    item_token_ids: List[List[int]] = []
    item_group_labels: List[str] = []
    item_depths: List[int] = []
    item_search_texts: List[Dict[str, str]] = []

    for idx, item in enumerate(items):
        fields = [str(item.get(f) or "") for f in SEARCHABLE_TEXT_FIELDS]
        searchable_text = _norm_text(" ".join(fields))

        item_search_texts.append({
            field: _norm_text(str(item.get(field) or ""))
            for field in SEARCHABLE_TEXT_FIELDS
        })

        item_tokens = set(tokenize(searchable_text))
        item_tokens = {_norm_text(t) for t in item_tokens if _norm_text(t)}

        token_ids: List[int] = []
        for tok in sorted(item_tokens):
            tok_id = token_to_id.setdefault(tok, len(token_to_id))
            token_ids.append(tok_id)
            postings.setdefault(tok_id, set()).add(idx)

        item_token_ids.append(token_ids)
        item_group_labels.append(
            str(
                item.get("definition")
                or item.get("layout_name")
                or item.get("element_layout_name")
                or item.get("document_number")
                or item.get("layout_doc_number")
                or item.get("plm_id")
                or "Unnamed"
            )
        )
        item_depths.append(str(item.get("prim_path") or "").count("/"))

    df = {tok_id: len(item_ids) for tok_id, item_ids in postings.items()}

    return {
        "raw_items": items,
        "token_to_id": token_to_id,
        "id_to_token": {v: k for k, v in token_to_id.items()},
        "postings": postings,
        "df": df,
        "item_token_ids": item_token_ids,
        "item_group_labels": item_group_labels,
        "item_depths": item_depths,
        "exact_indexes": cat.get("index", {}),
        "item_search_texts": item_search_texts,
    }


def _get_search_index(cat: Dict[str, Any]) -> Dict[str, Any]:
    key = _catalog_cache_key(cat)
    cached = _SEARCH_INDEX_CACHE.get(key)
    if cached is not None:
        return cached

    idx = _build_search_index(cat)
    _SEARCH_INDEX_CACHE.clear()
    _SEARCH_INDEX_CACHE[key] = idx
    return idx


def _prune_descendant_results(results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    ordered = sorted(
        (r for r in results if r.get("prim_path")),
        key=lambda r: (r["prim_path"].count("/"), r["prim_path"])
    )

    kept: List[Dict[str, Any]] = []
    kept_paths: List[str] = []

    for r in ordered:
        p = r["prim_path"]
        if any(p.startswith(parent + "/") for parent in kept_paths):
            continue
        kept.append(r)
        kept_paths.append(p)

    return kept

def _canonicalize_token(tok: str) -> str:
    tok = _norm_text(tok)

    if tok.endswith("ies") and len(tok) > 4:
        return tok[:-3] + "y"
    if tok.endswith("s") and len(tok) > 3 and not tok.endswith("ss"):
        return tok[:-1]

    return tok

def _norm_text(s: str) -> str:
    return " ".join((s or "").lower().replace("-", " ").replace("_", " ").split())

def _expand_query_tokens(q_tokens: List[str]) -> List[str]:
    out: List[str] = []
    seen = set()

    def add(tok: str):
        tok = _norm_text(tok)
        if tok and tok not in seen:
            seen.add(tok)
            out.append(tok)

    for tok in q_tokens:
        base = _canonicalize_token(tok)
        add(base)
        add(tok)

    return out

def _canonical_query_tokens(q_tokens: List[str]) -> List[str]:
    out: List[str] = []
    seen = set()

    for tok in q_tokens:
        base = _canonicalize_token(tok)
        if base and base not in seen:
            seen.add(base)
            out.append(base)

    return out

def _fuzzy_ratio(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, _norm_text(a), _norm_text(b)).ratio()


def _correct_query_tokens(q_tokens: List[str], token_to_id: Dict[str, int]) -> List[str]:
    vocab = list(token_to_id.keys())
    out: List[str] = []
    seen = set()

    for qt in q_tokens:
        if qt in token_to_id:
            if qt not in seen:
                out.append(qt)
                seen.add(qt)
            continue

        for cand in difflib.get_close_matches(qt, vocab, n=2, cutoff=0.88):
            if cand not in seen:
                out.append(cand)
                seen.add(cand)

    return out


def _reduce_candidates(
    candidate_ids: set[int],
    matched_token_ids: List[int],
    postings: Dict[int, set[int]],
) -> set[int]:
    if not matched_token_ids:
        return candidate_ids

    rare_first = sorted(matched_token_ids, key=lambda tid: len(postings.get(tid, ())))
    reduced = set(candidate_ids)

    for tid in rare_first[:2]:
        reduced &= postings.get(tid, set())

    if reduced:
        return reduced

    reduced = set()
    for tid in rare_first[:2]:
        reduced |= (postings.get(tid, set()) & candidate_ids)

    return reduced or candidate_ids


def _score_candidate(
    item: Dict[str, Any],
    item_search_text: Dict[str, str],
    q_tokens: List[str],
    token_to_id: Dict[str, int],
    df: Dict[int, int],
) -> float:
    score = 0.0

    # Track which query tokens matched at least one field
    matched_q_tokens: set = set()

    for field, weight in FIELD_WEIGHTS.items():
        if not isinstance(weight, (int, float)):
            continue

        text = item_search_text.get(field, "")
        if not text:
            continue

        field_tokens = {_canonicalize_token(t) for t in tokenize(text)}

        for qt in q_tokens:
            if not qt:
                continue
            if qt in field_tokens:
                matched_q_tokens.add(qt)
                tok_id = token_to_id.get(qt)
                df_val = 1
                if tok_id is not None:
                    try:
                        df_val = int(df.get(tok_id, 1))
                    except Exception:
                        df_val = 1
                if df_val <= 0:
                    df_val = 1

                rarity_bonus = 1.0 / df_val
                score += float(weight) * (1.0 + 5.0 * rarity_bonus)

    # Strong bonus for matching ALL query tokens.
    # If the user said "warm dipole magnets" (3 tokens), an item matching
    # all 3 should score dramatically higher than one matching just 1.
    n_query = len(q_tokens)
    n_matched = len(matched_q_tokens)

    if n_query > 1 and n_matched > 0:
        match_ratio = n_matched / n_query

        if n_matched == n_query:
            # All tokens matched — strong bonus
            score *= 3.0
        elif match_ratio >= 0.66:
            # Most tokens matched — moderate bonus
            score *= 1.5
        else:
            # Less than 2/3 of tokens matched — heavy penalty
            # This pushes partial matches far down the ranking
            score *= 0.15

    qnorm = _norm_text(" ".join(q_tokens))
    if qnorm:
        if qnorm == _norm_text(str(item.get("document_number") or "")):
            score += 50.0
        if qnorm == _norm_text(str(item.get("plm_id") or "")):
            score += 50.0
        if qnorm == _norm_text(str(item.get("layout_doc_number") or "")):
            score += 40.0
        if qnorm == _norm_text(str(item.get("layout_name") or "")):
            score += 35.0
        if qnorm == _norm_text(str(item.get("element_layout_name") or "")):
            score += 35.0
        if qnorm == _norm_text(str(item.get("region_fullname") or "")):
            score += 35.0
        if qnorm == _norm_text(str(item.get("region_ip") or "")):
            score += 35.0
        if qnorm == _norm_text(str(item.get("region_cell") or "")):
            score += 30.0
        if qnorm == _norm_text(str(item.get("region_floor") or "")):
            score += 25.0
        if qnorm == _norm_text(str(item.get("region_side") or "")):
            score += 20.0

    return float(score)


def _count_matched_query_tokens(
    item_search_text: Dict[str, str],
    q_tokens: List[str],
) -> int:
    if not q_tokens:
        return 0

    item_tokens: set[str] = set()
    for field in SEARCHABLE_TEXT_FIELDS:
        text = item_search_text.get(field, "")
        if not text:
            continue
        item_tokens.update(_canonicalize_token(t) for t in tokenize(text))

    return sum(1 for qt in q_tokens if qt and qt in item_tokens)

def _try_exact_identifier_match(cat: Dict[str, Any], query: str) -> Optional[Dict[str, Any]]:
    items = cat.get("items", [])
    idx = cat.get("index", {})

    exact_maps = [
        idx.get("by_document_number", {}),
        idx.get("by_plm_id", {}),
        idx.get("by_layout_doc_number", {}),
        idx.get("by_layout_name_exact", {}),
        idx.get("by_element_layout_name_exact", {}),
        idx.get("by_region_fullname_exact", {}),
        idx.get("by_region_cell_exact", {}),
        idx.get("by_region_floor_exact", {}),
        idx.get("by_region_side_exact", {}),
        idx.get("by_region_ip_exact", {}),
    ]

    raw_query = (query or "").strip()
    normalized_query = _norm_text(raw_query)

    probe_values = [
        raw_query,
        normalized_query,
        raw_query.upper(),
        raw_query.lower(),
        normalized_query.upper(),
        normalized_query.lower(),
    ]

    for mp in exact_maps:
        for probe in probe_values:
            item_ids = mp.get(probe)
            if not item_ids:
                continue

            results = []
            for i in item_ids:
                item = items[i]
                results.append({
                    "prim_path": item["prim_path"],
                    "score": 100.0,
                    **{f: item.get(f) for f in SEARCHABLE_TEXT_FIELDS},
                    "parent_path": item.get("parent_path"),
                })

            results = _prune_descendant_results(results)
            affected_paths = [r["prim_path"] for r in results]

            return {
                "ok": True,
                "query": raw_query,
                "count": len(results),
                "results": results,
                "affected_paths": affected_paths,
                "requires_clarification": False,
                "clarification_prompt": None,
                "clarification_text": None,
                "candidate_groups": [],
                "recommended_action": "select_or_apply" if affected_paths else "none",
                "suggestion": None,
                "classification": "clear" if affected_paths else "none",
                "broad_query": False,
                "narrowing_hints": [],
                "match_count": len(affected_paths),
                "broad_scope": "clear" if affected_paths else "none",
                "safe_to_apply": bool(affected_paths),
            }

    return None

def _make_narrowing_hints(query: str, candidate_groups: list[dict]) -> list[str]:
    q = (query or "").strip()
    hints = [
        f'Specify a type for "{q}"',
        f'Specify a region, sector, or area for "{q}"',
        f'Specify a parent assembly for "{q}"',
    ]

    labels = [g.get("label") for g in candidate_groups[:3] if g.get("label")]
    for label in labels:
        hints.append(f'Use a more specific name like "{label}"')

    # remove duplicates while preserving order
    out = []
    seen = set()
    for h in hints:
        if h not in seen:
            seen.add(h)
            out.append(h)
    return out[:5]


def _region_values(item: Dict[str, Any]) -> List[str]:
    return [
        _norm_text(str(item.get("region_fullname") or "")),
        _norm_text(str(item.get("region_ip") or "")),
        _norm_text(str(item.get("region_cell") or "")),
        _norm_text(str(item.get("region_floor") or "")),
        _norm_text(str(item.get("region_side") or "")),
    ]


def _query_matches_region(item: Dict[str, Any], normalized_query: str) -> bool:
    if not normalized_query:
        return False
    return normalized_query in {value for value in _region_values(item) if value}


def _preferred_region_label(item: Dict[str, Any]) -> str:
    region_fullname = str(item.get("region_fullname") or "").strip()
    if region_fullname:
        return region_fullname

    parts = [
        str(item.get("region_ip") or "").strip(),
        str(item.get("region_cell") or "").strip(),
        str(item.get("region_floor") or "").strip(),
        str(item.get("region_side") or "").strip(),
    ]
    label = " ".join(part for part in parts if part)
    return label or "Region"


def _classify_search_result(
    query: str,
    candidate_groups: list[dict],
    results: list[dict],
    action_intent: str | None = None,
) -> dict:
    if not results:
        return {
            "classification": "none",
            "requires_clarification": False,
            "recommended_action": "none",
            "clarification_text": None,
            "suggestion": None,
            "broad_query": False,
            "narrowing_hints": [],
            "match_count": 0,
            "broad_scope": "none",
            "safe_to_apply": False,
        }

    top_score = candidate_groups[0]["top_score"] if candidate_groups else 0.0
    second_score = candidate_groups[1]["top_score"] if len(candidate_groups) > 1 else 0.0
    score_gap = top_score - second_score
    top_label = candidate_groups[0]["label"] if candidate_groups else None

    total_results = len(results)
    total_groups = len(candidate_groups)
    top_group_count = candidate_groups[0]["count"] if candidate_groups else 0
    intent = (action_intent or "").strip().lower()
    low_risk_intents = {"select", "highlight", "find", "search"}
    scene_apply_intents = {"hide_except", "ghost_except", "focus"}
    broad_count = total_results > 25 or top_group_count > 10 or total_groups > 6

    dominant_group = (
        total_groups == 1
        or (
            candidate_groups
            and top_group_count >= max(10, int(0.75 * total_results))
            and total_groups <= 3
        )
    )

    if broad_count:
        hints = _make_narrowing_hints(query, candidate_groups)

        if dominant_group and total_results <= 300 and intent in (low_risk_intents | scene_apply_intents):
            return {
                "classification": "broad_actionable",
                "requires_clarification": False,
                "recommended_action": "select_or_apply",
                "clarification_text": (
                    f"I found {total_results} matches for '{query}' and they form one coherent set."
                ),
                "suggestion": top_label,
                "broad_query": True,
                "narrowing_hints": hints,
                "match_count": total_results,
                "broad_scope": "coherent_many",
                "safe_to_apply": True,
            }

        return {
            "classification": "broad_confirm",
            "requires_clarification": True,
            "recommended_action": "narrow_or_confirm",
            "clarification_text": (
                f"I found {total_results} matches for '{query}'. "
                f"Do you want me to apply this to all of them, or narrow by type, sector, or parent assembly?"
            ),
            "suggestion": top_label,
            "broad_query": True,
            "narrowing_hints": hints,
            "match_count": total_results,
            "broad_scope": "coherent_many" if dominant_group else "mixed_many",
            "safe_to_apply": False,
        }

    # 2) ambiguous
    if len(candidate_groups) > 1 and score_gap <= 1.2:
        group_names = [g["label"] for g in candidate_groups[:5]]
        return {
            "classification": "ambiguous",
            "requires_clarification": True,
            "recommended_action": "ask_clarification",
            "clarification_text": f"I found several plausible matches for '{query}': {', '.join(group_names)}. Which one did you mean?",
            "suggestion": top_label,
            "broad_query": False,
            "narrowing_hints": [],
            "match_count": total_results,
            "broad_scope": "multiple_groups",
            "safe_to_apply": False,
        }

    # 3) weak match
    if top_score < 4.5 and top_label:
        return {
            "classification": "weak_match",
            "requires_clarification": True,
            "recommended_action": "ask_clarification",
            "clarification_text": f'Did you mean "{top_label}"?',
            "suggestion": top_label,
            "broad_query": False,
            "narrowing_hints": [],
            "match_count": total_results,
            "broad_scope": "weak",
            "safe_to_apply": False,
        }

    # 4) clear
    return {
        "classification": "clear",
        "requires_clarification": False,
        "recommended_action": "select_or_apply",
        "clarification_text": None,
        "suggestion": top_label,
        "broad_query": False,
        "narrowing_hints": [],
        "match_count": total_results,
        "broad_scope": "clear",
        "safe_to_apply": True,
    }

def search_text(
    query: str,
    max_results: int | None = None,
    action_intent: str | None = None,
) -> Dict[str, Any]:
    
    t0 = time.perf_counter()
    print(f"[TIMING] search_text:start query={query!r} action_intent={action_intent!r} max_results={max_results}")
    
    query = (query or "").strip()

    if max_results is not None:
        try:
            max_results = int(max_results)
        except Exception:
            max_results = None

        if max_results <= 0:
            max_results = None

    if not query:
        return {
            "ok": False,
            "query": query,
            "count": 0,
            "results": [],
            "affected_paths": [],
            "requires_clarification": False,
            "clarification_prompt": None,
            "clarification_text": None,
            "candidate_groups": [],
            "recommended_action": "none",
            "suggestion": None,
            "classification": "none",
            "broad_query": False,
            "narrowing_hints": [],
            "match_count": 0,
            "broad_scope": "none",
            "safe_to_apply": False,
        }

    cat = load_catalog_for_stage()
    if not cat:
        return {
            "ok": False,
            "query": query,
            "error": "no_catalog",
            "count": 0,
            "results": [],
            "affected_paths": [],
            "requires_clarification": False,
            "clarification_prompt": None,
            "clarification_text": None,
            "candidate_groups": [],
            "recommended_action": "none",
            "suggestion": None,
            "classification": "none",
            "broad_query": False,
            "narrowing_hints": [],
            "match_count": 0,
            "broad_scope": "none",
            "safe_to_apply": False,
        }
    
    t_index = time.perf_counter()
    print(f"[TIMING] search_text:index ready in {t_index - t0:.3f}s")

    normalized_query = _norm_text(query)

    exact = _try_exact_identifier_match(cat, normalized_query)
    if exact is not None:
        return exact

    index = _get_search_index(cat)
    items = index["raw_items"]
    token_to_id = index["token_to_id"]
    postings = index["postings"]
    df = index["df"]

    raw_q_tokens = list(dict.fromkeys(tokenize(normalized_query)))
    raw_q_tokens = [_norm_text(t) for t in raw_q_tokens if _norm_text(t)]

    expanded_q_tokens = _expand_query_tokens(raw_q_tokens)
    canonical_q_tokens = _canonical_query_tokens(raw_q_tokens)

    t_tokens = time.perf_counter()
    print(
        f"[TIMING] search_text:tokenization took {t_tokens - t_index:.3f}s "
        f"raw={raw_q_tokens} expanded={expanded_q_tokens} canonical={canonical_q_tokens}"
    )

    matched_token_ids: List[int] = []
    candidate_ids: set[int] = set()

    for qt in expanded_q_tokens:
        tok_id = token_to_id.get(qt)
        if tok_id is not None:
            matched_token_ids.append(tok_id)
            candidate_ids |= postings.get(tok_id, set())

    corrected_tokens: List[str] = []
    if not candidate_ids and expanded_q_tokens:
        if len(expanded_q_tokens) <= 2 and len(token_to_id) <= 20000:
            corrected_tokens = _correct_query_tokens(expanded_q_tokens, token_to_id)
            for qt in corrected_tokens:
                tok_id = token_to_id.get(qt)
                if tok_id is not None:
                    matched_token_ids.append(tok_id)
                    candidate_ids |= postings.get(tok_id, set())

    if not candidate_ids:
        return {
            "ok": True,
            "query": query,
            "count": 0,
            "results": [],
            "affected_paths": [],
            "requires_clarification": False,
            "clarification_prompt": None,
            "clarification_text": None,
            "candidate_groups": [],
            "recommended_action": "none",
            "suggestion": f"No strong matches found for '{query}'." if query else None,
            "classification": "none",
            "broad_query": False,
            "narrowing_hints": [],
            "match_count": 0,
            "broad_scope": "none",
            "safe_to_apply": False,
        }

    if len(candidate_ids) > 200:
        candidate_ids = _reduce_candidates(candidate_ids, matched_token_ids, postings)

    t_candidates = time.perf_counter()
    print(f"[TIMING] search_text:candidate collection took {t_candidates - t_tokens:.3f}s candidates={len(candidate_ids)}")

    scoring_tokens = canonical_q_tokens if canonical_q_tokens else [_canonicalize_token(t) for t in corrected_tokens]
    item_search_texts = index["item_search_texts"]

    scored: List[tuple[float, int, Dict[str, Any]]] = []
    for item_idx in candidate_ids:
        item = items[item_idx]
        score = _score_candidate(
            item=item,
            item_search_text=item_search_texts[item_idx],
            q_tokens=scoring_tokens,
            token_to_id=token_to_id,
            df=df,
        )

        if score <= 0.0:
            continue

        scored.append((score, item_idx, item))

    scored.sort(key=lambda x: (-x[0], index["item_depths"][x[1]], x[2].get("prim_path", "")))

    # Drop weak partial matches: if the query has multiple tokens, remove
    # results that score less than 20% of the best result.  This eliminates
    # items that matched only 1 of 3 query words.
    if scored and len(scoring_tokens) > 1:
        best_score = scored[0][0]
        min_threshold = best_score * 0.2
        scored = [(s, idx, item) for s, idx, item in scored if s >= min_threshold]

    # For 3+ token queries, prefer candidates that match the full query
    # vocabulary. This prevents broad 2-of-3 partial matches such as plain
    # "dipole magnets" from overwhelming a more specific query like
    # "warm dipole magnets".
    if scored and len(scoring_tokens) >= 3:
        scored_with_match_counts: List[tuple[float, int, Dict[str, Any], int]] = []
        best_match_count = 0

        for score, item_idx, item in scored:
            matched_count = _count_matched_query_tokens(
                item_search_texts[item_idx],
                scoring_tokens,
            )
            if matched_count > best_match_count:
                best_match_count = matched_count
            scored_with_match_counts.append((score, item_idx, item, matched_count))

        if best_match_count >= len(scoring_tokens):
            scored = [
                (score, item_idx, item)
                for score, item_idx, item, matched_count in scored_with_match_counts
                if matched_count >= len(scoring_tokens)
            ]

    t_score = time.perf_counter()
    print(f"[TIMING] search_text:scoring took {t_score - t_candidates:.3f}s scored={len(scored)}")
    raw_results: List[Dict[str, Any]] = []

    candidate_cap = None if max_results is None else max_results * 3
    selected_scored = scored if candidate_cap is None else scored[:candidate_cap]

    for score, item_idx, item in selected_scored:
        raw_results.append({
            "prim_path": item["prim_path"],
            "score": round(score, 6),
            **{f: item.get(f) for f in SEARCHABLE_TEXT_FIELDS},
            "parent_path": item.get("parent_path"),
            "_item_idx": item_idx,
        })

    raw_results = _prune_descendant_results(raw_results)
    if max_results is not None:
        raw_results = raw_results[:max_results]

    candidate_groups_map: Dict[str, Dict[str, Any]] = {}

    for result in raw_results:
        item_idx = result["_item_idx"]
        item = items[item_idx]

        if item_idx < len(index["item_group_labels"]):
            label = index["item_group_labels"][item_idx]
        else:
            label = (
                item.get("definition")
                or item.get("layout_name")
                or item.get("element_layout_name")
                or item.get("document_number")
                or item.get("layout_doc_number")
                or item.get("plm_id")
                or "Unnamed"
            )

        if _query_matches_region(item, normalized_query):
            label = _preferred_region_label(item)

        score_value = result.get("score")
        if not isinstance(score_value, (int, float)):
            score_value = 0.0

        group = candidate_groups_map.setdefault(label, {
            "label": str(label),
            "count": 0,
            "paths": [],
            "top_score": float(score_value),
        })

        group["count"] += 1
        group["paths"].append(result["prim_path"])
        if score_value > group["top_score"]:
            group["top_score"] = float(score_value)

    candidate_groups = sorted(
        candidate_groups_map.values(),
        key=lambda g: (-g["top_score"], -g["count"], g["label"])
    )

    t_group = time.perf_counter()
    print(f"[TIMING] search_text:group/classify took {t_group - t_score:.3f}s")
    print(f"[TIMING] search_text:TOTAL {t_group - t0:.3f}s")

    for r in raw_results:
        r.pop("_item_idx", None)

    classification_info = _classify_search_result(
        query=query,
        candidate_groups=candidate_groups,
        results=raw_results,
        action_intent=action_intent,
    )

    affected_paths = [r["prim_path"] for r in raw_results]

    return {
        "ok": True,
        "query": query,
        "count": len(raw_results),
        "results": raw_results,
        "affected_paths": affected_paths,
        "candidate_groups": candidate_groups[:10],
        **classification_info,
    }
