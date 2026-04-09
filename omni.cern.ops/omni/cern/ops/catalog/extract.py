from __future__ import annotations
import re
from typing import Optional, Iterator
from pxr import UsdGeom

# PLM metadata fields
PLM_CLASSIFICATION  = "cern:plm:classification"
PLM_DESCRIPTION     = "cern:plm:keyed_name"
PLM_DRAWING_REF     = "cern:plm:drawing_reference"
PLM_ID              = "cern:plm:id"
PLM_ITEM_NUMBER     = "cern:plm:item_number"
PLM_MATERIAL        = "cern:plm:material"
PLM_REVISION        = "cern:plm:revision"
PLM_STATE           = "cern:plm:state"

# Layout metadata fields
LAYOUT_ANCHOR = "cern:layout:anchor"
LAYOUT_DCUM_EXPIRY_DAY = "cern:layout:dcum_expiry_day"
LAYOUT_DCUM_EXPIRY_TAG = "cern:layout:dcum_expiry_tag"
LAYOUT_DCUM_VALID_FROM_DAY = "cern:layout:dcum_valid_from_day"
LAYOUT_DCUM_VALID_FROM_TAG = "cern:layout:dcum_valid_from_tag"
LAYOUT_DESCRIPTION = "cern:layout:description"
LAYOUT_DETAIL = "cern:layout:detail"
LAYOUT_DETAIL_DESCRIPTION = "cern:layout:detail_description"
LAYOUT_DETAIL_ID = "cern:layout:detail_id"
LAYOUT_DETAIL_TEXT = "cern:layout:detail_text"
LAYOUT_DOC_NUMBER = "cern:layout:doc_number"
LAYOUT_DOC_REF_ID = "cern:layout:doc_ref_id"
LAYOUT_DOC_REVISION = "cern:layout:doc_revision"
LAYOUT_ID = "cern:layout:layout_id"
LAYOUT_NAME = "cern:layout:layout_name"
LAYOUT_TYPE_ID = "cern:layout:layout_type_id"
LAYOUT_TYPE_NAME = "cern:layout:layout_type_name"
LAYOUT_MACHINE = "cern:layout:machine"
LAYOUT_MODEL_TRANSFORM_DESCRIPTION = "cern:layout:model_transform_description"
LAYOUT_MODEL_TRANSFORM_ID = "cern:layout:model_transform_id"
LAYOUT_MODEL_TRANSFORM_NAME = "cern:layout:model_transform_name"

ELEMENT_ANCHOR = "cern:element:anchor"
ELEMENT_DCUM_END = "cern:element:dcum_end"
ELEMENT_DCUM_START = "cern:element:dcum_start"
ELEMENT_DESCRIPTION = "cern:element:description"
ELEMENT_LAYOUT_NAME = "cern:element:layout_name"
ELEMENT_LAYOUT_TYPE_NAME = "cern:element:layout_type_name"
ELEMENT_MACHINE = "cern:element:machine"

REGION_CELL = "cern:region:cell"
REGION_FLOOR = "cern:region:floor"
REGION_FULLNAME = "cern:region:fullname"
REGION_IP = "cern:region:ip"
REGION_S_START = "cern:region:s_start"
REGION_S_END = "cern:region:s_end"
REGION_SIDE = "cern:region:side"

def extract_plm_fields(prim) -> dict:
    return {
        "plm_classification": clean(get_attr_str(prim, PLM_CLASSIFICATION)),
        "plm_description":    trim_leading_words(clean(get_attr_str(prim, PLM_DESCRIPTION)), 2),
        "plm_drawing_ref":    clean(get_attr_str(prim, PLM_DRAWING_REF)),
        "plm_id":             clean(get_attr_str(prim, PLM_ID)),
        "plm_item_number":    clean(get_attr_str(prim, PLM_ITEM_NUMBER)),
        "plm_material":       clean(get_attr_str(prim, PLM_MATERIAL)),
        "plm_revision":       clean(get_attr_str(prim, PLM_REVISION)),
        "plm_state":          clean(get_attr_str(prim, PLM_STATE)),
    }

def extract_layout_fields(prim) -> dict:
    return {
        "layout_anchor": clean(get_attr_str(prim, LAYOUT_ANCHOR)),
        "layout_dcum_expiry_day": clean(get_attr_str(prim, LAYOUT_DCUM_EXPIRY_DAY)),
        "layout_dcum_expiry_tag": clean(get_attr_str(prim, LAYOUT_DCUM_EXPIRY_TAG)),
        "layout_dcum_valid_from_day": clean(get_attr_str(prim, LAYOUT_DCUM_VALID_FROM_DAY)),
        "layout_dcum_valid_from_tag": clean(get_attr_str(prim, LAYOUT_DCUM_VALID_FROM_TAG)),
        "layout_description": clean(get_attr_str(prim, LAYOUT_DESCRIPTION)),
        "layout_detail": clean(get_attr_str(prim, LAYOUT_DETAIL)),
        "layout_detail_description": clean(get_attr_str(prim, LAYOUT_DETAIL_DESCRIPTION)),
        "layout_detail_id": clean(get_attr_str(prim, LAYOUT_DETAIL_ID)),
        "layout_detail_text": clean(get_attr_str(prim, LAYOUT_DETAIL_TEXT)),
        "layout_doc_number": clean(get_attr_str(prim, LAYOUT_DOC_NUMBER)),
        "layout_doc_ref_id": clean(get_attr_str(prim, LAYOUT_DOC_REF_ID)),
        "layout_doc_revision": clean(get_attr_str(prim, LAYOUT_DOC_REVISION)),
        "layout_id": clean(get_attr_str(prim, LAYOUT_ID)),
        "layout_name": clean(get_attr_str(prim, LAYOUT_NAME)),
        "layout_type_id": clean(get_attr_str(prim, LAYOUT_TYPE_ID)),
        "layout_type_name": clean(get_attr_str(prim, LAYOUT_TYPE_NAME)),
        "layout_machine": clean(get_attr_str(prim, LAYOUT_MACHINE)),
        "layout_model_transform_description": clean(get_attr_str(prim, LAYOUT_MODEL_TRANSFORM_DESCRIPTION)),
        "layout_model_transform_id": clean(get_attr_str(prim, LAYOUT_MODEL_TRANSFORM_ID)),
        "layout_model_transform_name": clean(get_attr_str(prim, LAYOUT_MODEL_TRANSFORM_NAME)),

        "element_anchor": clean(get_attr_str(prim, ELEMENT_ANCHOR)),
        "element_dcum_end": clean(get_attr_str(prim, ELEMENT_DCUM_END)),
        "element_dcum_start": clean(get_attr_str(prim, ELEMENT_DCUM_START)),
        "element_description": clean(get_attr_str(prim, ELEMENT_DESCRIPTION)),
        "element_layout_name": clean(get_attr_str(prim, ELEMENT_LAYOUT_NAME)),
        "element_layout_type_name": clean(get_attr_str(prim, ELEMENT_LAYOUT_TYPE_NAME)),
        "element_machine": clean(get_attr_str(prim, ELEMENT_MACHINE)),

        "region_cell": clean(get_attr_str(prim, REGION_CELL)),
        "region_floor": clean(get_attr_str(prim, REGION_FLOOR)),
        "region_fullname": clean(get_attr_str(prim, REGION_FULLNAME)),
        "region_ip": clean(get_attr_str(prim, REGION_IP)),
        "region_s_start": clean(get_attr_str(prim, REGION_S_START)),
        "region_s_end": clean(get_attr_str(prim, REGION_S_END)),
        "region_side": clean(get_attr_str(prim, REGION_SIDE)),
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


def trim_leading_words(s: Optional[str], count: int) -> Optional[str]:
    if s is None:
        return None

    parts = s.split()
    if len(parts) <= count:
        return s

    trimmed = " ".join(parts[count:]).strip()
    return trimmed or None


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
