"""Pure Python coordinate-math helpers — zero Kit/omni dependencies.

Extracted here so the logic can be unit-tested outside the Kit runtime.
All functions are stateless and use only Python builtins.
"""

# ---------------------------------------------------------------------------
# ENU ↔ NDC  (linear scale-translate)
# ---------------------------------------------------------------------------

def enu_to_ndc(east_m, north_m, scale_x, scale_y, tx, ty):
    """Map ENU metres → scene NDC using pre-computed scale/translate."""
    return east_m * scale_x + tx, north_m * scale_y + ty


def ndc_to_enu(ndc_x, ndc_y, scale_x, scale_y, tx, ty):
    """Inverse of enu_to_ndc."""
    return (ndc_x - tx) / scale_x, (ndc_y - ty) / scale_y


# ---------------------------------------------------------------------------
# Screen pixels → NDC
# ---------------------------------------------------------------------------

def screen_px_to_ndc(px, py, widget_w, widget_h):
    """Convert screen pixel (Y-down) to NDC (Y-up, ±1).

    Screen (0,0) is top-left; NDC (-1,1) is top-left when Y-up.
    """
    return 2.0 * px / widget_w - 1.0, -2.0 * py / widget_h + 1.0


# ---------------------------------------------------------------------------
# View parameters: compute ENU→NDC scale/translate for a given view rect
# ---------------------------------------------------------------------------

def view_params(min_x, max_x, min_y, max_y, widget_aspect, margin=0.92):
    """Return (scale_x, scale_y, tx, ty) that map the view rect to NDC ±margin.

    Adjusts the view extents so that metres-per-pixel is equal in X and Y
    (no distortion).  The longer DXF dimension fills the full ±margin;
    the shorter one is padded to match the widget aspect ratio.

    Parameters
    ----------
    min_x, max_x, min_y, max_y : ENU extent of the view in metres.
    widget_aspect               : widget width / height (e.g. 2.0 for 16:9).
    margin                      : fraction of ±1 used for content (default 0.92).
    """
    range_x = (max_x - min_x) or 1.0
    range_y = (max_y - min_y) or 1.0
    cx = (min_x + max_x) / 2.0
    cy = (min_y + max_y) / 2.0

    data_aspect = range_x / range_y

    if data_aspect > widget_aspect:
        # DXF is wider than widget → expand Y to compensate
        range_y = range_x / widget_aspect
    elif data_aspect < widget_aspect:
        # DXF is taller than widget → expand X to compensate
        range_x = range_y * widget_aspect

    scale_x = 2.0 * margin / range_x
    scale_y = 2.0 * margin / range_y
    tx = -cx * scale_x
    ty = -cy * scale_y
    return scale_x, scale_y, tx, ty


# ---------------------------------------------------------------------------
# Row-major 4×4 matrix helpers (USD / sc.Matrix44 convention)
# ---------------------------------------------------------------------------
# sc.Matrix44 takes 16 individual float arguments.
# These helpers return the 16 values as a tuple so they can be:
#   • unit-tested without importing Kit, and
#   • splatted directly: sc.Matrix44(*scale_translate_values(...))

def scale_translate_values(scale_x, scale_y, tx, ty):
    """16 row-major values for a scale-then-translate transform.

    Applies as:  p' = p · M  (row-vector convention)
      x' = x * scale_x + tx
      y' = y * scale_y + ty
    """
    return (
        scale_x, 0.0,     0.0, 0.0,
        0.0,     scale_y, 0.0, 0.0,
        0.0,     0.0,     1.0, 0.0,
        tx,      ty,      0.0, 1.0,
    )


def rotation_translate_values(c, s, tx, ty, tz=0.1):
    """16 row-major values for rotate-around-Z then translate.

    The rotation maps local +Y (forward) to the heading direction:
      heading = atan2(east_component, north_component)
      c, s = cos(heading), sin(heading)

    Heading=0 (North) → +Y unchanged.
    Heading=π/2 (East) → +Y maps to +X.
    """
    return (
         c,  -s, 0.0, 0.0,
         s,   c, 0.0, 0.0,
        0.0, 0.0, 1.0, 0.0,
        tx,  ty,  tz,  1.0,
    )
