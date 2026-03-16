from __future__ import annotations
import re
from typing import Optional, Iterator
from pxr import UsdGeom

# PLM metadata fields
PLM_CLASSIFICATION  = "cern:plm:classification"
PLM_DESCRIPTION     = "cern:plm:description"
PLM_DRAWING_REF     = "cern:plm:drawing_reference"
PLM_ID              = "cern:plm:id"
PLM_ITEM_NUMBER     = "cern:plm:item_number"
PLM_MATERIAL        = "cern:plm:material"
PLM_REVISION        = "cern:plm:revision"
PLM_STATE           = "cern:plm:state"


def extract_plm_fields(prim) -> dict:
    return {
        "plm_classification": clean(get_attr_str(prim, PLM_CLASSIFICATION)),
        "plm_description":    clean(get_attr_str(prim, PLM_DESCRIPTION)),
        "plm_drawing_ref":    clean(get_attr_str(prim, PLM_DRAWING_REF)),
        "plm_id":             clean(get_attr_str(prim, PLM_ID)),
        "plm_item_number":    clean(get_attr_str(prim, PLM_ITEM_NUMBER)),
        "plm_material":       clean(get_attr_str(prim, PLM_MATERIAL)),
        "plm_revision":       clean(get_attr_str(prim, PLM_REVISION)),
        "plm_state":          clean(get_attr_str(prim, PLM_STATE)),
    }


def extract_parent_scope(prim) -> str:
    parent = prim.GetParent()
    return str(parent.GetPath()) if parent else ""


def get_attr_str(prim, name: str) -> Optional[str]:
    attr = prim.GetAttribute(name)
    if attr and attr.IsValid():
        v = attr.Get()
        return None if v is None else str(v)
    return None


def clean(s: Optional[str]) -> Optional[str]:
    if s is None:
        return None
    s = s.strip()
    return s if s else None


_token_re = re.compile(r"[A-Za-z0-9]+")

def tokenize(text: str):
    return [m.group(0).lower() for m in _token_re.finditer(text or "")]


def iter_prims(stage, xforms_only: bool = True) -> Iterator:
    for prim in stage.Traverse():
        if not prim.IsActive() or not prim.IsDefined():
            continue
        if xforms_only:
            if UsdGeom.Xformable(prim):
                yield prim
        else:
            yield prim
