# Extracts HOOPS metadata fields from a prim and provides small helpers for ID parsing + tokenization.

from __future__ import annotations
import re
from typing import Optional, Tuple

DEFINITION = "omni:hoops:metadata:Definition"              # human label
DESCRIPTION_REF = "omni:hoops:metadata:DescriptionRef"     # optional provenance/label
DESCRIPTION_INST = "omni:hoops:metadata:DescriptionInst"   # you requested this be stored
INSTANCE_NAME = "omni:hoops:metadata:InstanceName"         # e.g. "ST1128906_01.7" or "ADD_C.2"
PART_NUMBER = "omni:hoops:metadata:PartNumber"             # DesignID / PartNumber, e.g. "ST0124693_01"

# General "something.suffix" matcher (suffix can be numeric or not)
_dot_suffix_re = re.compile(r"^(?P<prefix>.+?)\.(?P<suffix>[^.]+)$")

def extract_design_instance_ids(prim) -> Tuple[Optional[str], Optional[str]]:
    """
    Returns (design_id, instance_name_raw)

    IMPORTANT:
    - design_id is the prim's own PartNumber (DesignID)
    - instance_name_raw is the prim's own InstanceName (not derived)
    We do NOT assume children share parent's PartNumber or instance scheme.
    """
    design_id = _clean(_get_attr_str(prim, PART_NUMBER))
    inst_raw = _clean(_get_attr_str(prim, INSTANCE_NAME))
    return design_id, inst_raw


def extract_display_name(prim) -> Optional[str]:
    return _clean(_get_attr_str(prim, DEFINITION))


def extract_description_ref(prim) -> Optional[str]:
    return _clean(_get_attr_str(prim, DESCRIPTION_REF))


def extract_description_inst(prim) -> Optional[str]:
    return _clean(_get_attr_str(prim, DESCRIPTION_INST))


def extract_instance_name_raw(prim) -> Optional[str]:
    # kept for convenience/backward compatibility with your builder imports
    return _clean(_get_attr_str(prim, INSTANCE_NAME))


def extract_parent_scope(prim) -> str:
    parent = prim.GetParent()
    return str(parent.GetPath()) if parent else ""


# -------- Parsing helpers (used by builder to create keys) --------

def parse_dot_suffix(value: Optional[str]) -> Optional[str]:
    """
    If value looks like 'prefix.suffix', return 'suffix', else None.
    Works for:
      - 'ST0632769_01.1' -> '1'
      - 'ADD_C.2' -> '2'
      - 'K0152338MQ.1' -> '1'
    """
    if not value:
        return None
    m = _dot_suffix_re.match(value.strip())
    return m.group("suffix") if m else None


def matches_design_instance_name(design_id: Optional[str], instance_name: Optional[str]) -> Optional[str]:
    """
    If instance_name is exactly '<design_id>.<suffix>', return suffix, else None.
    Useful for detecting top-level assembly instances where InstanceName encodes the design.
    Example:
      design_id='ST0632769_01', instance_name='ST0632769_01.1' -> '1'
      design_id='ST0632769_01', instance_name='ADD_C.2' -> None
    """
    if not design_id or not instance_name:
        return None
    m = _dot_suffix_re.match(instance_name.strip())
    if not m:
        return None
    return m.group("suffix") if m.group("prefix") == design_id else None


# -------- Internal helpers --------

def _get_attr_str(prim, name: str) -> Optional[str]:
    attr = prim.GetAttribute(name)
    if attr and attr.IsValid():
        v = attr.Get()
        return None if v is None else str(v)
    return None


def _clean(s: Optional[str]) -> Optional[str]:
    if s is None:
        return None
    s = s.strip()
    return s if s else None


_token_re = re.compile(r"[A-Za-z0-9]+")

def tokenize(text: str):
    return [m.group(0).lower() for m in _token_re.finditer(text or "")]
