from __future__ import annotations

from typing import Any, Dict, List, Optional, Set

import omni.usd
from pxr import Gf
import asyncio

from .. import state as ops_state
from .visibility import (
    _apply_visibility_map,
    _capture_visibility_snapshot,
    _clear_all_session_visibility,
    _compute_tree_visibility_maps,
    _get_session_layer,
    _infer_scene_scope_root,
    _valid_existing_paths,
)
from .camera import (
    _capture_camera_pose,
    _restore_camera_pose,
    _compute_prims_centroid_and_radius,
    _compute_target_camera_pose_no_rotation,
    _compute_prims_bbox_centroid_extents_radius,
    _compute_target_camera_pose_corner_above,
    _get_active_camera_path,
    _animate_camera_to,
    _build_scene_bbox_lists,
    _pick_best_camera_position,
    _pick_best_camera_position_gpu,
)

CAMERA_ANIMATION_ENABLED = True



# Public scene operations

def hide_except(
    keep_paths: List[str],
    root_path: str = None,
    source_query: Optional[str] = None,
) -> Dict[str, Any]:

    stage = get_stage()
    if stage is None:
        return {"ok": False, "error": "no_stage"}

    valid_keep_paths = _valid_existing_paths(stage, keep_paths)
    if not valid_keep_paths:
        return {
            "ok": False,
            "error": "empty_keep_paths",
            "affected_paths": [],
            "warnings": ["No valid target paths were found."],
            "undo_hint": "No changes were applied.",
        }

    if root_path is None:
        root_path = _infer_scene_scope_root(stage, valid_keep_paths)
    if not root_path:
        return {
            "ok": False,
            "error": "multiple_scene_roots",
            "affected_paths": list(valid_keep_paths),
            "warnings": [
                "The selected objects do not fall under one unique scene root."
            ],
            "undo_hint": "No changes were applied.",
        }

    if _get_session_layer(stage) is None:
        return {"ok": False, "error": "no_session_layer"}

    err, touched, prev_map, new_map = _compute_tree_visibility_maps(
        stage=stage,
        keep_paths=valid_keep_paths,
        root_path=root_path,
        non_keep_visibility="invisible",
    )
    if err:
        return {
            "ok": False,
            "error": err,
            "affected_paths": list(valid_keep_paths),
            "undo_hint": "No changes were applied.",
        }

    st = ops_state.get_state()
    prev_active_view = ops_state.active_view_to_dict(st.active_view)
    applied = _apply_visibility_map(stage, new_map)

    new_active_view = {
        "mode": "hide_except",
        "label": f"Show Only ({len(valid_keep_paths)} target paths)",
        "root_path": root_path,
        "focus_paths": list(valid_keep_paths),
        "affected_paths": list(touched),
        "source_query": source_query,
    }
    st.active_view = ops_state.active_view_from_dict(new_active_view)

    _cam_pose_before = _capture_camera_pose(stage)
    _record_operation(
        action="hide_except",
        label=new_active_view["label"],
        touched_paths=touched,
        previous_visibility=prev_map,
        new_visibility=new_map,
        previous_active_view=prev_active_view,
        new_active_view=new_active_view,
        camera_pose_before=_cam_pose_before,
    )
    _emit_active_view_changed()
    _auto_frame(valid_keep_paths)

    return {
        "ok": True,
        "mode": "hide_except",
        "root_path": root_path,
        "count": len(valid_keep_paths),
        "affected_paths": list(valid_keep_paths),
        "touched_paths": list(touched),
        "touched_count": len(touched),
        "applied_count": applied,
        "undo_hint": "Use cern.scene.undo or cern.scene.reset_view.",
    }


def reset_view() -> Dict[str, Any]:
    st = ops_state.get_state()

    if st.active_view.mode == "none" and not st.undo_stack:
        return {"ok": True, "cleared_prims": 0, "message": "View already at baseline."}

    stage = get_stage()
    if stage is None:
        return {"ok": False, "error": "no_stage"}

    if _get_session_layer(stage) is None:
        return {"ok": False, "error": "no_session_layer"}

    touched: Set[str] = set()
    for entry in st.undo_stack:
        touched.update(entry.touched_paths)
    if st.active_view.affected_paths:
        touched.update(st.active_view.affected_paths)

    current_touched = _valid_existing_paths(stage, list(touched))
    prev_map = {}

    prev_map = _capture_visibility_snapshot(stage, current_touched)
    new_map = {p: None for p in current_touched}
    applied = _apply_visibility_map(stage, new_map)
    _clear_all_session_visibility(stage)

    prev_active_view = ops_state.active_view_to_dict(st.active_view)
    new_active_view = ops_state.active_view_to_dict(ops_state.ActiveViewState())

    reset_entry = ops_state.UndoEntry(
        action="reset_view",
        label="Reset View",
        touched_paths=current_touched,
        previous_visibility=prev_map,
        new_visibility=new_map,
        previous_active_view=prev_active_view,
        new_active_view=new_active_view,
    )
    st.undo_stack.append(reset_entry)
    st.redo_stack.clear()
    st.active_view = ops_state.ActiveViewState()
    st.active_workset = None

    _emit_undo_redo_changed()
    _emit_active_view_changed()
    first_pose = next(
        (e.camera_pose_before for e in st.undo_stack if e.camera_pose_before),
        reset_entry.camera_pose_before,
    )
    if first_pose:
        _restore_camera_pose(stage, first_pose)

    return {
        "ok": True,
        "cleared_prims": applied,
        "affected_paths": current_touched,
        "undo_hint": "Use cern.scene.undo to restore the previous view.",
    }


def focus_on(prim_paths: List[str]) -> Dict[str, Any]:
    ctx = omni.usd.get_context()
    stage = ctx.get_stage()
    if stage is None:
        return {"ok": False, "warnings": ["No stage available."], "affected_paths": []}

    centroid, extents, radius = _compute_prims_bbox_centroid_extents_radius(stage, prim_paths)
    if centroid is None or extents is None or radius is None:
        return {
            "ok": False,
            "warnings": ["Could not compute bounds for the requested objects."],
            "affected_paths": list(prim_paths or []),
        }

    # Select the target prims immediately so the info window shows their metadata.
    select_prim_paths(prim_paths, replace=True)

    async def _run():
        try:
            camera_path = _get_active_camera_path(stage)

            containment_boxes, occlusion_boxes = _build_scene_bbox_lists(
                stage, exclude_paths=list(prim_paths), target_radius=radius
            )
            pose = _capture_camera_pose(stage)
            current_cam_pos = Gf.Vec3d(*pose["translate"]) if pose else None

            # Use GPU-based scoring: tests top heuristic candidates with
            # instance segmentation to find the position with the best
            # actual visibility of the target.
            target_pos = await _pick_best_camera_position_gpu(
                stage=stage,
                camera_path=camera_path,
                centroid=centroid,
                extents=extents,
                radius=radius,
                containment_boxes=containment_boxes,
                occlusion_boxes=occlusion_boxes,
                current_cam_pos=current_cam_pos,
            )

            if target_pos is None:
                # Fallback to heuristic-only
                target_pos = _pick_best_camera_position(
                    centroid=centroid,
                    extents=extents,
                    radius=radius,
                    containment_boxes=containment_boxes,
                    occlusion_boxes=occlusion_boxes,
                    current_cam_pos=current_cam_pos,
                )

            print(
                f"[focus_on] camera={camera_path} centroid={centroid} "
                f"extents={extents} radius={radius:.3f} target_pos={target_pos}"
            )

            await _animate_camera_to(stage, camera_path, target_pos, look_at=centroid)

        except Exception as e:
            import traceback
            print(f"[focus_on] failed inside _run: {e}")
            traceback.print_exc()

    try:
        asyncio.ensure_future(_run())
    except Exception as e:
        import traceback
        print(f"[focus_on] failed to schedule animation: {e}")
        traceback.print_exc()
        return {
            "ok": False,
            "warnings": [f"Could not schedule camera focus animation: {e}"],
            "affected_paths": list(prim_paths or []),
        }

    return {
        "ok": True,
        "framed_count": len(prim_paths),
        "affected_paths": list(prim_paths or []),
    }



def scene_undo() -> Dict[str, Any]:
    st = ops_state.get_state()
    if not st.undo_stack:
        return {"ok": False, "error": "nothing_to_undo"}

    stage = get_stage()
    if stage is None:
        return {"ok": False, "error": "no_stage"}

    entry = st.undo_stack.pop()

    applied = _apply_visibility_map(stage, entry.previous_visibility)
    if all(v is None for v in entry.previous_visibility.values()):
        _clear_all_session_visibility(stage)

    st.active_view = ops_state.active_view_from_dict(entry.previous_active_view)
    st.redo_stack.append(entry)
    st.active_workset = None

    _emit_undo_redo_changed()
    _emit_active_view_changed()
    if entry.camera_pose_before:
        _restore_camera_pose(stage, entry.camera_pose_before)

    return {
        "ok": True,
        "action": entry.action,
        "label": entry.label,
        "restored_count": applied,
        "affected_paths": list(entry.touched_paths),
        "undo_hint": "Use cern.scene.redo to reapply.",
    }


def scene_redo() -> Dict[str, Any]:
    st = ops_state.get_state()
    if not st.redo_stack:
        return {"ok": False, "error": "nothing_to_redo"}

    stage = get_stage()
    if stage is None:
        return {"ok": False, "error": "no_stage"}

    entry = st.redo_stack.pop()

    applied = _apply_visibility_map(stage, entry.new_visibility)

    st.active_view = ops_state.active_view_from_dict(entry.new_active_view)
    st.undo_stack.append(entry)

    _emit_undo_redo_changed()
    _emit_active_view_changed()
    if entry.camera_pose_after:
        _restore_camera_pose(stage, entry.camera_pose_after)

    return {
        "ok": True,
        "action": entry.action,
        "label": entry.label,
        "reapplied_count": applied,
        "affected_paths": list(entry.touched_paths),
        "undo_hint": "Use cern.scene.undo to revert.",
    }


def get_stage():
    ctx = omni.usd.get_context()
    return ctx.get_stage()



def select_prim_paths(prim_paths: List[str], replace: bool = True) -> Dict[str, Any]:
    stage = get_stage()
    if stage is None:
        return {"ok": False, "error": "no_stage", "affected_paths": []}

    ctx = omni.usd.get_context()
    sel = ctx.get_selection()

    valid: List[str] = []
    for p in prim_paths:
        try:
            if stage.GetPrimAtPath(p).IsValid():
                valid.append(p)
        except Exception:
            pass

    if replace:
        sel.set_selected_prim_paths(valid, True)
    else:
        cur = sel.get_selected_prim_paths()
        merged = list(dict.fromkeys(list(cur) + valid))
        sel.set_selected_prim_paths(merged, True)

    return {
        "ok": True,
        "count": len(valid),
        "affected_paths": valid,
        "undo_hint": "Selection is non-destructive.",
    }



# Scene events / state bookkeeping

def _emit_active_view_changed():
    st = ops_state.get_state()
    ops_state.emit(
        ops_state.VIEW_STATE_CHANGED,
        {"active_view": ops_state.active_view_to_dict(st.active_view)},
    )

def _emit_undo_redo_changed():
    st = ops_state.get_state()
    ops_state.emit(
        ops_state.UNDO_REDO_CHANGED,
        {"undo_count": len(st.undo_stack), "redo_count": len(st.redo_stack)},
    )

def _record_operation(
    *,
    action: str,
    label: str,
    touched_paths: List[str],
    previous_visibility: Dict[str, Optional[str]],
    new_visibility: Dict[str, Optional[str]],
    previous_active_view: Dict[str, Any],
    new_active_view: Dict[str, Any],
    camera_pose_before: Optional[dict] = None,
) -> None:
    st = ops_state.get_state()
    entry = ops_state.UndoEntry(
        action=action,
        label=label,
        touched_paths=list(touched_paths),
        previous_visibility=dict(previous_visibility),
        new_visibility=dict(new_visibility),
        previous_active_view=dict(previous_active_view),
        new_active_view=dict(new_active_view),
        camera_pose_before=camera_pose_before,
    )
    st.undo_stack.append(entry)
    st.redo_stack.clear()
    _emit_undo_redo_changed()


def _auto_frame(prim_paths: List[str]) -> None:
    async def _run():
        try:
            if not CAMERA_ANIMATION_ENABLED:
                return
            stage = get_stage()
            if stage is None:
                return

            centroid, radius = _compute_prims_centroid_and_radius(stage, prim_paths)
            if centroid is None:
                return

            pose = _capture_camera_pose(stage)
            if not pose:
                return

            current_pos = Gf.Vec3d(*pose["translate"])
            target_pos = _compute_target_camera_pose_no_rotation(stage, centroid, radius, current_pos)
            if target_pos is None:
                return

            camera_path = _get_active_camera_path(stage)
            await _animate_camera_to(stage, camera_path, target_pos)

            st = ops_state.get_state()
            if st.undo_stack:
                st.undo_stack[-1].camera_pose_after = _capture_camera_pose(stage)
        except Exception as e:
            print(f"[auto_frame] failed: {e}")
    
        try:
            asyncio.ensure_future(_run())
        except Exception as e:
            import traceback
            print(f"[focus_on] failed to schedule animation: {e}")
            traceback.print_exc()
            return {
                "ok": False,
                "warnings": [f"Could not schedule camera focus animation: {e}"],
                "affected_paths": list(prim_paths or []),
            }



# Camera animation public flags

def set_camera_animation_enabled(enabled: bool) -> None:
    global CAMERA_ANIMATION_ENABLED
    CAMERA_ANIMATION_ENABLED = bool(enabled)

def get_camera_animation_enabled() -> bool:
    return CAMERA_ANIMATION_ENABLED
