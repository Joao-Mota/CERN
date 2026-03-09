# iterates prims in the stage, applies filters (e.g., “Xforms only” vs “include meshes”)

from __future__ import annotations
from typing import Iterator
from pxr import UsdGeom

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

