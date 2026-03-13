from __future__ import annotations
import re
from typing import Optional, Tuple, Iterator
from pxr import UsdGeom

DEFINITION = "omni:hoops:metadata:Definition"              # human label
DESCRIPTION_REF = "omni:hoops:metadata:DescriptionRef" 
DESCRIPTION_INST = "omni:hoops:metadata:DescriptionInst"  
INSTANCE_NAME = "omni:hoops:metadata:InstanceName"         # e.g. "ST1128906_01.7" or "ADD_C.2"
PART_NUMBER = "omni:hoops:metadata:PartNumber"             # DesignID / PartNumber, e.g. "ST0124693_01"

_dot_suffix_re = re.compile(r"^(?P<prefix>.+?)\.(?P<suffix>[^.]+)$")

def extract_design_instance_ids(prim) -> Tuple[Optional[str], Optional[str]]:
    design_id = clean(get_attr_str(prim, PART_NUMBER))
    inst_raw = clean(get_attr_str(prim, INSTANCE_NAME))
    return design_id, inst_raw


def extract_display_name(prim) -> Optional[str]:
    return clean(get_attr_str(prim, DEFINITION))

def extract_description_ref(prim) -> Optional[str]:
    return clean(get_attr_str(prim, DESCRIPTION_REF))

def extract_description_inst(prim) -> Optional[str]:
    return clean(get_attr_str(prim, DESCRIPTION_INST))

def extract_instance_name_raw(prim) -> Optional[str]:
    return clean(get_attr_str(prim, INSTANCE_NAME))

def extract_parent_scope(prim) -> str:
    parent = prim.GetParent()
    return str(parent.GetPath()) if parent else ""


def parse_dot_suffix(value: Optional[str]) -> Optional[str]:
    """ 'ST0632769_01.1' -> '1' """
    if not value:
        return None
    m = _dot_suffix_re.match(value.strip())
    return m.group("suffix") if m else None


def matches_design_instance_name(design_id: Optional[str], instance_name: Optional[str]) -> Optional[str]:
    if not design_id or not instance_name:
        return None
    m = _dot_suffix_re.match(instance_name.strip())
    if not m:
        return None
    return m.group("suffix") if m.group("prefix") == design_id else None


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
    """
    Yield prims to index.
    - xforms_only=True: only UsdGeom.Xformable prims (assemblies/components)
    - xforms_only=False: include everything (you'll likely refine later)
    """
    for prim in stage.Traverse():
        if not prim.IsActive() or not prim.IsDefined():
            continue
        if xforms_only:
            if UsdGeom.Xformable(prim):
                yield prim
        else:
            yield prim
