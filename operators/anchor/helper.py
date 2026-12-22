"""
Temporary Anchor Helper Empty lifecycle, lossless Blender Snap backup/restore,
and bidirectional sync handlers (`depsgraph_update_post`, `save_pre`, `load_pre`).
"""

from __future__ import annotations

from contextlib import contextmanager
import json
import logging
from typing import Any, Dict, Optional, Tuple

import bpy
from bpy.app.handlers import persistent
from mathutils import Matrix, Vector

from ...bridge.meshing_options import blender_local_to_mc, mc_to_blender_local
from ...utils.world.regions import PROP_ANCHOR_HELPER, PROP_ANCHOR_TARGET, is_anchor_helper
from .properties import (
    _tag_view3d_redraw,
    get_anchor_edit_state,
    resolve_effective_container_anchor,
    snap_mc_anchor,
)

logger = logging.getLogger("MoziToolKit.Operators.Anchor.Helper")

_SYNC_GUARD_DEPTH: int = 0
_HANDLERS_REGISTERED: bool = False


def is_sync_guarded() -> bool:
    return _SYNC_GUARD_DEPTH > 0


@contextmanager
def _sync_guard():
    global _SYNC_GUARD_DEPTH
    _SYNC_GUARD_DEPTH += 1
    try:
        yield
    finally:
        _SYNC_GUARD_DEPTH = max(0, _SYNC_GUARD_DEPTH - 1)


def _get_scene_state(scene: Optional[bpy.types.Scene]):
    return getattr(scene, "mozi_anchor_edit", None) if scene is not None else None


# ---------------------------------------------------------------------------
# Lossless User Snap Backup / Override / Restore (Blender 4.2 ~ 5.2+)
# ---------------------------------------------------------------------------

def _valid_enum_ids(obj: Any, prop_name: str) -> set[str]:
    try:
        rna_prop = obj.bl_rna.properties.get(prop_name)
        if rna_prop is not None and hasattr(rna_prop, "enum_items"):
            return {item.identifier for item in rna_prop.enum_items}
    except Exception:
        pass
    return set()


def snapshot_user_snap(scene: bpy.types.Scene, state: Any) -> bool:
    """Captures the user's current `scene.tool_settings` snap configuration once per edit session."""
    if scene is None or state is None or state.has_saved_snap:
        return False
    ts = getattr(scene, "tool_settings", None)
    if ts is None:
        return False

    snap_data: Dict[str, Any] = {}
    for attr in ("use_snap", "use_snap_translate", "use_snap_grid_absolute"):
        if hasattr(ts, attr):
            snap_data[attr] = bool(getattr(ts, attr))
    if hasattr(ts, "snap_target"):
        snap_data["snap_target"] = str(getattr(ts, "snap_target"))
    for set_attr in ("snap_elements", "snap_elements_base"):
        if hasattr(ts, set_attr):
            try:
                snap_data[set_attr] = sorted(str(x) for x in getattr(ts, set_attr))
            except Exception:
                pass

    state.saved_snap_json = json.dumps(snap_data)
    state.has_saved_snap = True
    return True


def apply_anchor_snap_override(scene: bpy.types.Scene, state: Any) -> bool:
    """
    Applies Blender's native Grid/Increment snap according to `state.snap_step`,
    backing up the user's original snap settings first.

    No-op when `state.keep_user_snap` is True.
    """
    if scene is None or state is None or state.keep_user_snap:
        return False
    ts = getattr(scene, "tool_settings", None)
    if ts is None:
        return False

    snapshot_user_snap(scene, state)

    try:
        step = float(getattr(state, "snap_step", "1.0") or "0.0")
    except (TypeError, ValueError):
        step = 1.0

    if step <= 0.0:
        if hasattr(ts, "use_snap"):
            ts.use_snap = False
        return True

    if hasattr(ts, "use_snap"):
        ts.use_snap = True
    if hasattr(ts, "use_snap_translate"):
        ts.use_snap_translate = True
    if hasattr(ts, "use_snap_grid_absolute"):
        ts.use_snap_grid_absolute = True

    if hasattr(ts, "snap_elements"):
        valid = _valid_enum_ids(ts, "snap_elements")
        chosen = {"GRID"} if "GRID" in valid else ({"INCREMENT"} if "INCREMENT" in valid else set())
        if chosen:
            try:
                ts.snap_elements = chosen
            except Exception as exc:
                logger.debug("Failed setting tool_settings.snap_elements=%s: %s", chosen, exc)

    return True


def restore_user_snap(scene: bpy.types.Scene, state: Any) -> bool:
    """Restores the backed-up `scene.tool_settings` snap configuration losslessly."""
    if scene is None or state is None or not state.has_saved_snap:
        return False
    ts = getattr(scene, "tool_settings", None)
    raw = state.saved_snap_json
    state.saved_snap_json = ""
    state.has_saved_snap = False
    if ts is None or not raw:
        return False

    try:
        snap_data = json.loads(raw)
    except Exception as exc:
        logger.debug("Failed parsing saved snap snapshot: %s", exc)
        return False

    if not isinstance(snap_data, dict):
        return False

    for attr in ("use_snap", "use_snap_translate", "use_snap_grid_absolute"):
        if attr in snap_data and hasattr(ts, attr):
            try:
                setattr(ts, attr, bool(snap_data[attr]))
            except Exception:
                pass

    if "snap_target" in snap_data and hasattr(ts, "snap_target"):
        valid = _valid_enum_ids(ts, "snap_target")
        val = str(snap_data["snap_target"])
        if not valid or val in valid:
            try:
                ts.snap_target = val
            except Exception:
                pass

    for set_attr in ("snap_elements", "snap_elements_base"):
        if set_attr in snap_data and hasattr(ts, set_attr):
            valid = _valid_enum_ids(ts, set_attr)
            items = {str(x) for x in (snap_data[set_attr] or ())}
            if valid:
                items &= valid
            if items:
                try:
                    setattr(ts, set_attr, items)
                except Exception:
                    pass

    return True


# ---------------------------------------------------------------------------
# Temporary Helper Empty Lifecycle & Bidirectional Sync
# ---------------------------------------------------------------------------

def get_anchor_helper(context: Optional[Any] = None, *, scene: Optional[bpy.types.Scene] = None) -> Optional[bpy.types.Object]:
    """Returns the live temporary Anchor Helper Empty for the current edit session, if valid."""
    sc = scene or (getattr(context, "scene", None) if context is not None else getattr(bpy.context, "scene", None))
    state = _get_scene_state(sc)
    if state is None or not state.is_editing or not state.helper_object:
        return None
    obj = bpy.data.objects.get(state.helper_object)
    if obj is None or not is_anchor_helper(obj):
        return None
    return obj


def _target_collection_for_root(root_obj: bpy.types.Object, scene: Optional[bpy.types.Scene]) -> Optional[bpy.types.Collection]:
    colls = getattr(root_obj, "users_collection", None)
    if colls:
        return colls[0]
    return getattr(scene, "collection", None) if scene is not None else None


def _remove_object_safe(obj: Optional[bpy.types.Object]) -> None:
    if obj is None:
        return
    try:
        if obj.name in bpy.data.objects:
            bpy.data.objects.remove(obj, do_unlink=True)
    except Exception as exc:
        logger.debug("Failed removing anchor helper object: %s", exc)


def remove_all_anchor_helpers(target_container_name: Optional[str] = None) -> int:
    """Removes temporary anchor helper Empties (optionally scoped to one container)."""
    removed = 0
    for obj in list(bpy.data.objects):
        if not is_anchor_helper(obj):
            continue
        if target_container_name is not None:
            if str(obj.get(PROP_ANCHOR_TARGET) or "") != target_container_name:
                continue
        _remove_object_safe(obj)
        removed += 1
    return removed


def spawn_anchor_helper(
    context: bpy.types.Context,
    root_obj: bpy.types.Object,
    preview_mc: Tuple[float, float, float],
) -> bpy.types.Object:
    """
    Creates, parents, configures, and selects the temporary Anchor Helper Empty under `root_obj`.
    """
    scene = getattr(context, "scene", None)
    view_layer = getattr(context, "view_layer", None)

    # Remove any previous helper bound to this container to guarantee 1:1 uniqueness
    remove_all_anchor_helpers(root_obj.name)

    helper_name = f"[MTK Anchor] {root_obj.name}"
    helper = bpy.data.objects.new(helper_name, None)

    # Distinctive visual identity (Sphere target + always in front + visible label)
    helper.empty_display_type = "SPHERE"
    helper.empty_display_size = 0.45
    helper.show_in_front = True
    helper.show_name = True
    helper.hide_render = True
    if hasattr(helper, "color"):
        helper.color = (1.0, 0.72, 0.12, 1.0)

    # Restrict transform to pure translation (anchors have no rotation/scale degrees of freedom)
    helper.lock_rotation = (True, True, True)
    helper.lock_rotation_w = True
    helper.lock_scale = (True, True, True)

    helper[PROP_ANCHOR_HELPER] = True
    helper[PROP_ANCHOR_TARGET] = root_obj.name

    coll = _target_collection_for_root(root_obj, scene)
    if coll is not None and helper.name not in coll.objects:
        coll.objects.link(helper)

    # Parent directly to root with identity parent inverse so helper.location == container local coords
    locked = resolve_effective_container_anchor(root_obj)
    local_co = mc_to_blender_local(preview_mc, locked)
    helper.parent = root_obj
    helper.matrix_parent_inverse = Matrix.Identity(4)
    helper.location = Vector((float(local_co[0]), float(local_co[1]), float(local_co[2])))
    helper.rotation_euler = (0.0, 0.0, 0.0)
    helper.scale = (1.0, 1.0, 1.0)

    # Focus selection on the helper Empty so the user can immediately press G or drag the Move gizmo
    if view_layer is not None:
        try:
            view_layer.update()
            for obj in list(view_layer.objects.selected):
                if obj is not None:
                    obj.select_set(False)
            helper.select_set(True)
            view_layer.objects.active = helper
            view_layer.update()
        except Exception as exc:
            logger.debug("Failed selecting anchor helper Empty: %s", exc)

    return helper


def sync_helper_from_preview(context: Optional[Any] = None, *, scene: Optional[bpy.types.Scene] = None) -> bool:
    """Pushes `state.preview_anchor_mc` onto the live temporary helper Empty's local `location`."""
    sc = scene or (getattr(context, "scene", None) if context is not None else getattr(bpy.context, "scene", None))
    state = _get_scene_state(sc)
    if state is None or not state.is_editing:
        return False
    root_obj = bpy.data.objects.get(state.target_container) if state.target_container else None
    helper = get_anchor_helper(scene=sc)
    if root_obj is None or helper is None:
        return False

    locked = resolve_effective_container_anchor(root_obj)
    preview_mc = (
        float(state.preview_anchor_mc[0]),
        float(state.preview_anchor_mc[1]),
        float(state.preview_anchor_mc[2]),
    )
    local_co = mc_to_blender_local(preview_mc, locked)
    target_loc = Vector((float(local_co[0]), float(local_co[1]), float(local_co[2])))

    with _sync_guard():
        if (helper.location - target_loc).length > 1e-6:
            helper.location = target_loc
        if any(abs(v) > 1e-6 for v in helper.rotation_euler):
            helper.rotation_euler = (0.0, 0.0, 0.0)
        if any(abs(v - 1.0) > 1e-6 for v in helper.scale):
            helper.scale = (1.0, 1.0, 1.0)
    return True


def sync_preview_from_helper(
    scene: Optional[bpy.types.Scene] = None,
    *,
    snap_helper_location: bool = False,
) -> bool:
    """
    Pulls the live temporary helper Empty's `location` into `state.preview_anchor_mc`.

    - When `state.keep_user_snap` is True or `snap_step == 0.0`: preserves exact floating-point MC coords.
    - Otherwise: snaps the preview MC coordinate to `snap_step` (1.0m / 0.5m) without fighting
      Blender's active modal `G` transform; when `snap_helper_location=True` (explicit step change),
      also aligns `helper.location` onto the snapped grid point.
    """
    sc = scene or getattr(bpy.context, "scene", None)
    state = _get_scene_state(sc)
    if state is None or not state.is_editing:
        return False
    root_obj = bpy.data.objects.get(state.target_container) if state.target_container else None
    helper = get_anchor_helper(scene=sc)
    if root_obj is None or helper is None:
        return False

    locked = resolve_effective_container_anchor(root_obj)
    loc = helper.location
    raw_mc = blender_local_to_mc((float(loc.x), float(loc.y), float(loc.z)), locked)

    if state.keep_user_snap:
        eff_mc = raw_mc
    else:
        try:
            step = float(getattr(state, "snap_step", "1.0") or "0.0")
        except (TypeError, ValueError):
            step = 1.0
        eff_mc = snap_mc_anchor(raw_mc, step) if step > 0.0 else raw_mc

    cur = state.preview_anchor_mc
    changed = (
        abs(float(cur[0]) - eff_mc[0]) > 1e-5
        or abs(float(cur[1]) - eff_mc[1]) > 1e-5
        or abs(float(cur[2]) - eff_mc[2]) > 1e-5
    )

    with _sync_guard():
        if changed:
            state.preview_anchor_mc = eff_mc
        if snap_helper_location:
            snapped_local = mc_to_blender_local(eff_mc, locked)
            target_loc = Vector((float(snapped_local[0]), float(snapped_local[1]), float(snapped_local[2])))
            if (helper.location - target_loc).length > 1e-6:
                helper.location = target_loc

    return changed


def cleanup_anchor_edit(
    *,
    context: Optional[Any] = None,
    scene: Optional[bpy.types.Scene] = None,
    restore_selection: bool = True,
) -> bool:
    """
    Exits Anchor Edit mode cleanly: deletes the temporary helper Empty, restores the user's
    original Blender snap settings, and optionally restores selection back to the container.
    """
    ctx = context or getattr(bpy, "context", None)
    sc = scene or (getattr(ctx, "scene", None) if ctx is not None else None)
    state = _get_scene_state(sc)
    if state is None:
        remove_all_anchor_helpers()
        return False

    target_name = state.target_container
    helper_name = state.helper_object
    prev_active_name = state.prev_active_object
    was_editing = bool(state.is_editing or helper_name or state.has_saved_snap)

    # 1. Restore user's snap configuration unconditionally if backed up
    restore_user_snap(sc, state)

    # 2. Clear editing flags before removing object (prevents re-entrant depsgraph cleanup)
    with _sync_guard():
        state.is_editing = False
        state.target_container = ""
        state.helper_object = ""
        state.prev_active_object = ""

    # 3. Delete the helper Empty
    if helper_name:
        _remove_object_safe(bpy.data.objects.get(helper_name))
    if target_name:
        remove_all_anchor_helpers(target_name)

    # 4. Restore selection to the owning container (or previous active object)
    view_layer = getattr(ctx, "view_layer", None) if ctx is not None else None
    if restore_selection and view_layer is not None:
        restore_obj = (
            bpy.data.objects.get(target_name)
            or (bpy.data.objects.get(prev_active_name) if prev_active_name else None)
        )
        if restore_obj is not None:
            try:
                view_layer.update()
                for obj in list(view_layer.objects.selected):
                    if obj is not None:
                        obj.select_set(False)
                restore_obj.select_set(True)
                view_layer.objects.active = restore_obj
            except Exception as exc:
                logger.debug("Failed restoring active selection after anchor edit: %s", exc)

    _tag_view3d_redraw(ctx)
    if was_editing:
        from ...bridge.selector import notify_selector_host_state_changed

        notify_selector_host_state_changed(immediate=True)
    return was_editing


# ---------------------------------------------------------------------------
# Persistent Lifecycle Handlers (`depsgraph_update_post`, `save_pre`, `load_pre`)
# ---------------------------------------------------------------------------

@persistent
def _on_depsgraph_update(scene: bpy.types.Scene, _depsgraph: Any = None) -> None:
    if is_sync_guarded():
        return
    state = _get_scene_state(scene)
    if state is None or not state.is_editing:
        return

    root_obj = bpy.data.objects.get(state.target_container) if state.target_container else None
    helper = bpy.data.objects.get(state.helper_object) if state.helper_object else None

    # If the user manually deleted the helper Empty or the target container, gracefully
    # exit edit mode, restore user snap settings, and return selection to the container if alive.
    if root_obj is None or helper is None or not is_anchor_helper(helper):
        ctx = getattr(bpy, "context", None)
        same_scene = ctx is not None and getattr(ctx, "scene", None) is scene
        cleanup_anchor_edit(
            context=ctx if same_scene else None,
            scene=scene,
            restore_selection=same_scene and root_obj is not None,
        )
        return

    if sync_preview_from_helper(scene, snap_helper_location=False):
        from ...bridge.selector import notify_selector_host_state_changed

        notify_selector_host_state_changed(immediate=True)


@persistent
def _on_save_pre(_dummy: Any = None) -> None:
    """Prevent temporary anchor helper Empties and overridden snap settings from saving into `.blend`."""
    for sc in list(getattr(bpy.data, "scenes", ())):
        state = _get_scene_state(sc)
        if state is not None and (state.is_editing or state.has_saved_snap or state.helper_object):
            cleanup_anchor_edit(scene=sc, restore_selection=False)
    remove_all_anchor_helpers()


@persistent
def _on_load_pre(_dummy: Any = None) -> None:
    for sc in list(getattr(bpy.data, "scenes", ())):
        state = _get_scene_state(sc)
        if state is not None and (state.is_editing or state.has_saved_snap or state.helper_object):
            cleanup_anchor_edit(scene=sc, restore_selection=False)
    remove_all_anchor_helpers()


def register_handlers() -> None:
    global _HANDLERS_REGISTERED
    if _HANDLERS_REGISTERED:
        return
    if _on_depsgraph_update not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(_on_depsgraph_update)
    if _on_save_pre not in bpy.app.handlers.save_pre:
        bpy.app.handlers.save_pre.append(_on_save_pre)
    if _on_load_pre not in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.append(_on_load_pre)
    _HANDLERS_REGISTERED = True


def unregister_handlers() -> None:
    global _HANDLERS_REGISTERED
    for sc in list(getattr(bpy.data, "scenes", ())):
        state = _get_scene_state(sc)
        if state is not None and (state.is_editing or state.has_saved_snap or state.helper_object):
            cleanup_anchor_edit(scene=sc, restore_selection=False)
    remove_all_anchor_helpers()

    for handler_list, fn in (
        (bpy.app.handlers.depsgraph_update_post, _on_depsgraph_update),
        (bpy.app.handlers.save_pre, _on_save_pre),
        (bpy.app.handlers.load_pre, _on_load_pre),
    ):
        while fn in handler_list:
            handler_list.remove(fn)
    _HANDLERS_REGISTERED = False
