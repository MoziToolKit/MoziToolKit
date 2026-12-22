"""
Hierarchy, container, UUID deduplication, and 3D Selector coordination helpers
for Minecraft Save containers.

Delegates all upward/downward hierarchy resolution to the canonical SSOT in
`utils.world.hierarchy` so both Unified and Region-chunked multi-layer containers
(`Root -> Meshes/VoxelClouds -> Mesh_R_x_z / Cloud_R_x_z`) resolve identically.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple
import uuid

from ...bridge.selector import AsyncApplyPending
from ...utils.world.hierarchy import (
    get_container_type,
    is_mtk_container,
    resolve_hierarchy,
)

logger = logging.getLogger("MoziToolKit.Operators.Save.Utils")

NEW_CONTAINER_APPLY_KEY = "__new__"


@dataclass
class PendingSelectorApply:
    """Deferred 3D Selector apply payload consumed by Save Import / Refresh operators."""

    dimension: str
    min_coord: Tuple[int, int, int]
    max_coord: Tuple[int, int, int]
    meshing_opts: Dict[str, Any]
    on_done: Optional[Callable[[bool, str], None]] = None


_PENDING_SELECTOR_APPLIES: Dict[str, PendingSelectorApply] = {}


def register_pending_selector_apply(key: str, payload: PendingSelectorApply) -> None:
    """Registers a deferred 3D Selector apply payload for an upcoming Save operator call."""
    _PENDING_SELECTOR_APPLIES[key] = payload


def pop_pending_selector_apply(key: str) -> Optional[PendingSelectorApply]:
    """Pops and returns the pending 3D Selector apply payload for `key`, if any."""
    return _PENDING_SELECTOR_APPLIES.pop(key, None)


def clear_pending_selector_apply(key: str) -> None:
    """Removes any unconsumed pending 3D Selector apply payload for `key`."""
    _PENDING_SELECTOR_APPLIES.pop(key, None)


def is_save_root_container(obj: Optional[Any]) -> bool:
    """Checks whether an object is a root Empty container for an imported Minecraft save."""
    if not obj or not is_mtk_container(obj):
        return False
    return get_container_type(obj) == "SAVE"


def is_save_child_object(obj: Optional[Any]) -> bool:
    """Checks whether an object is any descendant (sub-container, mesh, or cloud) of a Save container."""
    if not obj or is_save_root_container(obj):
        return False
    ctx = resolve_hierarchy(obj)
    if ctx.root is not None and ctx.container_type == "SAVE":
        return True
    if getattr(obj, "type", "") != "EMPTY" and hasattr(obj, "get"):
        if obj.get("mtk:is_save_mesh") or obj.get("mozi_save_uuid"):
            return True
    return False


def resolve_save_container(
    obj: Optional[Any],
) -> Tuple[Optional[Any], Optional[Any], Optional[Any]]:
    """
    Resolves `(root_container, mesh_child, cloud_child)` for any object
    belonging to a Minecraft Save container hierarchy (Unified or Region-chunked).
    """
    if not obj:
        return None, None, None

    ctx = resolve_hierarchy(obj)
    if ctx.root is not None and ctx.container_type == "SAVE":
        return ctx.root, ctx.primary_mesh, ctx.point_cloud

    # Standalone save mesh without an enclosing root container
    if getattr(obj, "type", "") == "MESH" and hasattr(obj, "get") and obj.get("mozi_save_uuid"):
        return None, obj, ctx.point_cloud

    return None, None, None


def _stamp_save_uuid_recursive(root_obj: Any, new_uuid: str) -> None:
    """Updates `mozi_save_uuid` and `mtk:container_id` on a Save root and its descendants."""
    stack = [root_obj]
    visited: set[int] = set()
    while stack:
        cur = stack.pop()
        if cur is None or id(cur) in visited:
            continue
        visited.add(id(cur))
        if hasattr(cur, "__setitem__"):
            try:
                cur["mozi_save_uuid"] = new_uuid
                cur["mtk:container_id"] = new_uuid
            except Exception:
                pass
        for child in getattr(cur, "children", ()) or ():
            stack.append(child)


def deduplicate_save_container_uuids() -> int:
    """Detects `Shift+D` duplicated Save containers sharing a `mozi_save_uuid` and mints fresh UUIDs.

    Returns the number of duplicate containers reassigned.
    """
    reassigned = 0
    try:
        import bpy
        from ...utils.system.save_registry import get_save_registry

        roots_by_uuid: Dict[str, list[Any]] = {}
        for obj in bpy.data.objects:
            if not is_save_root_container(obj):
                continue
            uid = str(obj.get("mozi_save_uuid") or obj.get("mtk:container_id") or "")
            if uid:
                roots_by_uuid.setdefault(uid, []).append(obj)

        registry = None
        for uid, objs in roots_by_uuid.items():
            if len(objs) <= 1:
                continue
            # Keep the shortest / original name (e.g. "Save_World" before "Save_World.001")
            objs.sort(key=lambda o: (len(o.name), o.name))
            if registry is None:
                registry = get_save_registry()
            orig_info = registry.get_save_info(uid) or {}
            orig_dir = orig_info.get("world_dir")
            orig_dim = orig_info.get("dimension")
            orig_level = orig_info.get("level_name")

            for dup_obj in objs[1:]:
                new_uid = uuid.uuid4().hex
                _stamp_save_uuid_recursive(dup_obj, new_uid)
                if orig_dir:
                    try:
                        registry.register_save(
                            world_dir=orig_dir,
                            dimension=str(dup_obj.get("mtk_dimension") or orig_dim or "overworld"),
                            level_name=str(dup_obj.get("mtk_world_name") or orig_level or ""),
                            save_uuid=new_uid,
                        )
                    except Exception as exc:
                        logger.debug("Failed registering deduplicated save UUID %s: %s", new_uid, exc)
                reassigned += 1
    except Exception as exc:
        logger.debug("Failed deduplicating save container UUIDs: %s", exc)
    return reassigned


def ensure_unique_save_uuid(target: Optional[Any]) -> str:
    """Ensures `target` has a non-colliding `mozi_save_uuid`, returning its authoritative UUID."""
    if target is None or not hasattr(target, "get"):
        return ""
    deduplicate_save_container_uuids()
    return str(target.get("mozi_save_uuid") or target.get("mtk:container_id") or "")


def find_save_container_by_uuid(save_uuid: Optional[str]) -> Optional[Any]:
    """Finds a Blender root Save container Empty by its immutable `save_uuid` (resilient to renames)."""
    if not save_uuid:
        return None
    try:
        import bpy

        for obj in bpy.data.objects:
            if not is_save_root_container(obj):
                continue
            uid = str(obj.get("mozi_save_uuid") or obj.get("mtk:container_id") or "")
            if uid == save_uuid:
                return obj
    except Exception as exc:
        logger.debug("Failed locating save container %s: %s", save_uuid, exc)
    return None


def collect_world_save_targets(world_dir: Path) -> list[Dict[str, Any]]:
    """Collects all Blender root Save containers linked to `world_dir` as `TargetContainer` dicts.

    Reads live Blender panel edits (`mozi_save` and `mozi_meshing` once initialized, falling back
    to committed `mtk_*` custom properties), live `mozi_anchor_edit` helper state, and deduplicates
    any `Shift+D` cloned containers sharing a UUID.
    """
    targets: list[Dict[str, Any]] = []
    try:
        import bpy

        from ...bridge.config_validation import sanitize_dimension, sanitize_int_vec3_property
        from ...bridge.meshing_options import (
            parse_region_chunks,
            read_container_anchor,
            resolve_meshing_options,
        )
        from ...utils.system.dependencies import get_prefs
        from ...utils.system.save_registry import get_save_registry

        deduplicate_save_container_uuids()

        resolved_world = Path(world_dir).resolve()
        registry = get_save_registry()
        ctx = getattr(bpy, "context", None)
        prefs = get_prefs(ctx)
        scene = getattr(ctx, "scene", None) if ctx is not None else None
        anchor_edit = getattr(scene, "mozi_anchor_edit", None) if scene is not None else None

        for obj in bpy.data.objects:
            if not is_save_root_container(obj):
                continue
            save_uuid = str(obj.get("mozi_save_uuid") or obj.get("mtk:container_id") or "")
            if not save_uuid:
                continue
            reg_dir = registry.get_world_dir(save_uuid)
            if reg_dir is None:
                continue
            try:
                if Path(reg_dir).resolve() != resolved_world:
                    continue
            except OSError:
                continue

            save_props = getattr(obj, "mozi_save", None)
            if save_props is not None and getattr(save_props, "is_initialized", False):
                dim = sanitize_dimension(save_props.dimension, name="mozi_save.dimension")
                min_b = sanitize_int_vec3_property(
                    "mozi_save.min_coord", save_props.min_coord, (-64, -64, -64)
                )
                max_b = sanitize_int_vec3_property(
                    "mozi_save.max_coord", save_props.max_coord, (64, 320, 64)
                )
            else:
                dim = sanitize_dimension(obj.get("mtk_dimension", "overworld"), name="mtk_dimension")
                min_b = sanitize_int_vec3_property(
                    "mtk_min_coord", obj.get("mtk_min_coord", (-64, -64, -64)), (-64, -64, -64)
                )
                max_b = sanitize_int_vec3_property(
                    "mtk_max_coord", obj.get("mtk_max_coord", (64, 320, 64)), (64, 320, 64)
                )

            meshing_props = getattr(obj, "mozi_meshing", None)
            if meshing_props is not None and not getattr(meshing_props, "is_initialized", False):
                meshing_props = None

            resolved_opts = resolve_meshing_options(props=meshing_props, obj=obj, prefs=prefs)
            selector_opts = dict(resolved_opts)
            selector_opts["region_chunks"] = parse_region_chunks(
                resolved_opts.get("region_chunks", "4"), default=4
            )

            locked_anchor = read_container_anchor(obj)
            editing_this = bool(
                anchor_edit is not None
                and getattr(anchor_edit, "is_editing", False)
                and str(getattr(anchor_edit, "target_container", "")) == str(obj.name)
            )
            try:
                snap_step = float(getattr(anchor_edit, "snap_step", "1.0") or "1.0") if anchor_edit is not None else 1.0
            except (TypeError, ValueError):
                snap_step = 1.0
            preview_anchor = None
            if editing_this and anchor_edit is not None:
                p = anchor_edit.preview_anchor_mc
                preview_anchor = [float(p[0]), float(p[1]), float(p[2])]

            locked_list = (
                [float(locked_anchor[0]), float(locked_anchor[1]), float(locked_anchor[2])]
                if locked_anchor is not None
                else None
            )
            if preview_anchor is not None:
                selector_opts["origin_mode"] = "manual"
                selector_opts["origin_anchor"] = list(preview_anchor)
            elif locked_list is not None:
                selector_opts["origin_mode"] = "manual"
                selector_opts["origin_anchor"] = list(locked_list)
            elif isinstance(selector_opts.get("origin_anchor"), tuple):
                selector_opts["origin_anchor"] = list(selector_opts["origin_anchor"])

            targets.append(
                {
                    "id": save_uuid,
                    "name": str(obj.name),
                    "dimension": dim,
                    "min": [int(min_b[0]), int(min_b[1]), int(min_b[2])],
                    "max": [int(max_b[0]), int(max_b[1]), int(max_b[2])],
                    "meshing_options": selector_opts,
                    "anchor": {
                        "locked_anchor": locked_list,
                        "editing": editing_this,
                        "preview_anchor": preview_anchor,
                        "snap_step": snap_step,
                    },
                }
            )
    except Exception as exc:
        logger.debug("Failed collecting world save targets for %s: %s", world_dir, exc)

    targets.sort(key=lambda item: (item["name"].lower(), item["id"]))
    return targets


def _tag_blender_ui_redraw() -> None:
    try:
        import bpy

        ctx = getattr(bpy, "context", None)
        wm = getattr(ctx, "window_manager", None) if ctx is not None else None
        if wm is None:
            return
        for win in getattr(wm, "windows", ()):
            screen = getattr(win, "screen", None)
            if screen is None:
                continue
            for area in getattr(screen, "areas", ()):
                if area.type in ("VIEW_3D", "PROPERTIES"):
                    area.tag_redraw()
    except Exception:
        pass


def build_save_selector_draft_handler() -> Callable[
    [
        Optional[str],
        str,
        Optional[Tuple[int, int, int]],
        Optional[Tuple[int, int, int]],
        Dict[str, Any],
        Dict[str, Any],
    ],
    None,
]:
    """Builds the real-time Selector -> Blender draft sync handler (zero remesh, echo-guarded)."""

    def _on_draft_updated(
        target_id: Optional[str],
        sel_dim: str,
        sel_min: Optional[Tuple[int, int, int]],
        sel_max: Optional[Tuple[int, int, int]],
        meshing_opts: Dict[str, Any],
        anchor_state: Dict[str, Any],
    ) -> None:
        if not target_id:
            return
        target_obj = find_save_container_by_uuid(target_id)
        if target_obj is None:
            return

        import bpy

        from ...bridge.config_validation import sanitize_dimension, sanitize_int_vec3_property
        from ...bridge.meshing_options import (
            read_meshing_options_from_props,
            resolve_meshing_options,
            write_meshing_options_to_object,
        )
        from ...utils.system.dependencies import get_prefs
        from ..mesh.meshing_props import (
            ensure_object_meshing_props_initialized,
            sync_object_meshing_props,
        )
        from .properties import get_save_properties

        ctx = getattr(bpy, "context", None)
        prefs = get_prefs(ctx)
        changed_ui = False

        # 1. Sync per-container meshing options into `obj.mozi_meshing` + `obj["mtk_*"]`
        if meshing_opts:
            m_props = ensure_object_meshing_props_initialized(target_obj, prefs=prefs)
            if m_props is not None:
                prev_opts = read_meshing_options_from_props(m_props, log=logger)
                next_opts = resolve_meshing_options(
                    explicit=meshing_opts, props=m_props, obj=target_obj, prefs=prefs, log=logger
                )
                if next_opts != prev_opts:
                    write_meshing_options_to_object(target_obj, next_opts, log=logger)
                    sync_object_meshing_props(target_obj, next_opts, clear_dirty=False)
                    m_props.is_dirty = True
                    changed_ui = True

        # 2. Sync draft dimension & bounds into `obj.mozi_save` (keeping committed `mtk_*` intact until Apply)
        c_props = get_save_properties(target_obj, ensure_synced=True)
        if c_props is not None:
            norm_dim = sanitize_dimension(sel_dim, name="dimension")
            next_min = tuple(int(v) for v in sel_min) if sel_min is not None else tuple(c_props.min_coord)
            next_max = tuple(int(v) for v in sel_max) if sel_max is not None else tuple(c_props.max_coord)

            cur_dim = str(c_props.dimension)
            cur_min = tuple(int(v) for v in c_props.min_coord)
            cur_max = tuple(int(v) for v in c_props.max_coord)
            if norm_dim != cur_dim or next_min != cur_min or next_max != cur_max:
                c_props.suppress_dirty = True
                try:
                    c_props.dimension = norm_dim
                    c_props.min_coord = next_min
                    c_props.max_coord = next_max
                finally:
                    c_props.suppress_dirty = False
                committed_dim = sanitize_dimension(
                    target_obj.get("mtk_dimension", "overworld"), name="mtk_dimension"
                )
                committed_min = sanitize_int_vec3_property(
                    "mtk_min_coord", target_obj.get("mtk_min_coord", (-64, -64, -64)), (-64, -64, -64)
                )
                committed_max = sanitize_int_vec3_property(
                    "mtk_max_coord", target_obj.get("mtk_max_coord", (64, 320, 64)), (64, 320, 64)
                )
                c_props.is_dirty = (
                    norm_dim != committed_dim
                    or next_min != committed_min
                    or next_max != committed_max
                )
                changed_ui = True

        # 3. Bidirectional World Anchor preview sync with Blender's temporary `[MTK Anchor]` Helper Empty
        scene = getattr(ctx, "scene", None) if ctx is not None else None
        a_state = getattr(scene, "mozi_anchor_edit", None) if scene is not None else None
        if a_state is not None and isinstance(anchor_state, dict) and "editing" in anchor_state:
            from ..anchor.helper import (
                _sync_guard,
                apply_anchor_snap_override,
                cleanup_anchor_edit,
                spawn_anchor_helper,
                sync_helper_from_preview,
            )

            editing_this = bool(
                getattr(a_state, "is_editing", False)
                and str(getattr(a_state, "target_container", "")) == str(target_obj.name)
            )
            req_editing = bool(anchor_state.get("editing", False))

            # Sync snap_step enum cleanly ("0.0" | "0.5" | "1.0")
            raw_step = anchor_state.get("snap_step")
            if raw_step is not None:
                try:
                    step_f = float(raw_step)
                    step_id = "0.0" if step_f <= 0.01 else ("0.5" if abs(step_f - 0.5) < 0.25 else "1.0")
                    if str(getattr(a_state, "snap_step", "1.0")) != step_id:
                        with _sync_guard():
                            a_state.snap_step = step_id
                        changed_ui = True
                except (TypeError, ValueError):
                    pass

            if req_editing:
                preview = anchor_state.get("preview_anchor")
                if preview is None and isinstance(meshing_opts, dict):
                    preview = meshing_opts.get("origin_anchor")
                if isinstance(preview, (list, tuple)) and len(preview) == 3:
                    target_mc = (float(preview[0]), float(preview[1]), float(preview[2]))
                    if not editing_this:
                        if getattr(a_state, "is_editing", False) or getattr(a_state, "helper_object", ""):
                            cleanup_anchor_edit(context=ctx, scene=scene, restore_selection=False)
                        prev_active = getattr(ctx, "active_object", None) if ctx is not None else None
                        with _sync_guard():
                            a_state.prev_active_object = (
                                prev_active.name if prev_active is not None else target_obj.name
                            )
                            a_state.target_container = target_obj.name
                            a_state.preview_anchor_mc = target_mc
                            if scene is not None and not getattr(a_state, "keep_user_snap", False):
                                apply_anchor_snap_override(scene, a_state)
                            helper = spawn_anchor_helper(ctx, target_obj, target_mc)
                            a_state.helper_object = helper.name
                            a_state.is_editing = True
                        changed_ui = True
                    else:
                        cur_mc = a_state.preview_anchor_mc
                        if (
                            abs(float(cur_mc[0]) - target_mc[0]) > 1e-5
                            or abs(float(cur_mc[1]) - target_mc[1]) > 1e-5
                            or abs(float(cur_mc[2]) - target_mc[2]) > 1e-5
                        ):
                            with _sync_guard():
                                a_state.preview_anchor_mc = target_mc
                            sync_helper_from_preview(ctx, scene=scene)
                            changed_ui = True
            elif editing_this:
                cleanup_anchor_edit(context=ctx, scene=scene, restore_selection=True)
                changed_ui = True

        if changed_ui:
            _tag_blender_ui_redraw()

    return _on_draft_updated


def build_save_selector_commit_anchor_handler() -> Callable[
    [str, Tuple[float, float, float], bool],
    Optional[str],
]:
    """Builds the lightweight `CommitAnchor` handler (instant in-place recentering, zero `.mca` remesh)."""

    def _on_commit_anchor(
        target_id: str,
        anchor_mc: Tuple[float, float, float],
        compensate_in_place: bool,
    ) -> Optional[str]:
        import bpy

        from ..anchor.helper import cleanup_anchor_edit
        from ..anchor.properties import get_anchor_edit_state
        from ..anchor.recenter import apply_anchor_as_center

        target_obj = find_save_container_by_uuid(target_id)
        if target_obj is None:
            raise RuntimeError(f"Save container '{target_id}' not found in Blender.")

        ctx = getattr(bpy, "context", None)
        state = get_anchor_edit_state(ctx)
        if (
            state is not None
            and getattr(state, "is_editing", False)
            and str(getattr(state, "target_container", "")) == str(target_obj.name)
        ):
            cleanup_anchor_edit(context=ctx, restore_selection=True)

        res = apply_anchor_as_center(
            target_obj,
            (float(anchor_mc[0]), float(anchor_mc[1]), float(anchor_mc[2])),
            compensate_in_place=bool(compensate_in_place),
            context=ctx,
        )
        _tag_blender_ui_redraw()
        na = res["new_anchor"]
        return f"Anchor ({na[0]:.2f}, {na[1]:.2f}, {na[2]:.2f}) applied to '{target_obj.name}'"

    return _on_commit_anchor


def commit_selector_target_properties(
    target_obj: Any,
    dimension: str,
    min_coord: Tuple[int, int, int],
    max_coord: Tuple[int, int, int],
    meshing_opts: Dict[str, Any],
) -> None:
    """Commits selector bounds, dimension, and meshing options onto a Save container after refresh."""
    from ...bridge.meshing_options import write_meshing_options_to_object
    from ..mesh.meshing_props import sync_object_meshing_props
    from .properties import get_save_properties, sync_save_properties_to_custom_props

    c_props = get_save_properties(target_obj)
    if c_props is not None:
        c_props.suppress_dirty = True
        try:
            c_props.dimension = dimension
            c_props.min_coord = min_coord
            c_props.max_coord = max_coord
        finally:
            c_props.suppress_dirty = False
            c_props.is_dirty = False
            c_props.is_initialized = True
        sync_save_properties_to_custom_props(c_props, target_obj, None)
    else:
        target_obj["mtk_dimension"] = dimension
        target_obj["mtk_min_coord"] = list(min_coord)
        target_obj["mtk_max_coord"] = list(max_coord)
    write_meshing_options_to_object(target_obj, meshing_opts, log=logger)
    sync_object_meshing_props(target_obj, meshing_opts, clear_dirty=True)


def build_save_selector_apply_handler(
    *,
    world_dir: Path,
    import_opts: Optional[Dict[str, Any]] = None,
) -> Callable[
    [
        Optional[str],
        str,
        Tuple[int, int, int],
        Tuple[int, int, int],
        Dict[str, Any],
        bool,
    ],
    Any,
]:
    """Builds the unified `on_apply` callback shared by `import_minecraft_save` and `open_save_selector`.

    - Never mutates container properties before `refresh_save_mesh` succeeds (zero partial pollution).
    - Keeps 3D Selector `busy=True` until async modal / progressive region streaming actually finishes.
    """
    resolved_dir = Path(world_dir).resolve()
    fallback_opts = dict(import_opts or {})
    session_holder: list[Optional[Any]] = [None]

    def _on_apply(
        target_id: Optional[str],
        sel_dim: str,
        sel_min: Tuple[int, int, int],
        sel_max: Tuple[int, int, int],
        meshing_opts: Dict[str, Any],
        _close_after: bool,
    ) -> Any:
        import bpy

        from ...bridge.meshing_options import resolve_meshing_options
        from ...utils.system.dependencies import get_prefs

        prefs = get_prefs(getattr(bpy, "context", None))
        merged_explicit = dict(fallback_opts)
        if meshing_opts:
            merged_explicit.update(meshing_opts)
        resolved_opts = resolve_meshing_options(explicit=merged_explicit, prefs=prefs, log=logger)
        session = session_holder[0]
        done_cb = session.finish_apply if session is not None else None

        if target_id:
            existing_obj = find_save_container_by_uuid(target_id)
            if existing_obj is not None:
                payload = PendingSelectorApply(
                    dimension=sel_dim,
                    min_coord=sel_min,
                    max_coord=sel_max,
                    meshing_opts=resolved_opts,
                    on_done=done_cb,
                )
                register_pending_selector_apply(target_id, payload)
                if bpy.context.view_layer is not None:
                    bpy.context.view_layer.objects.active = existing_obj
                try:
                    ret = bpy.ops.mozi.refresh_save_mesh("EXEC_DEFAULT", run_async=True)
                except Exception as exc:
                    clear_pending_selector_apply(target_id)
                    logger.exception("Failed refreshing save mesh from 3D Selector")
                    if session is not None:
                        raise
                    return f"Refresh failed: {exc}"

                if "RUNNING_MODAL" in ret:
                    msg = f"Updating '{existing_obj.name}' ({sel_dim})..."
                    return AsyncApplyPending(msg) if session is not None else msg

                unconsumed = pop_pending_selector_apply(target_id)
                if "FINISHED" in ret:
                    # If an operator stub returned FINISHED without consuming the pending payload,
                    # commit container properties now that success is confirmed.
                    if unconsumed is not None:
                        commit_selector_target_properties(
                            existing_obj, sel_dim, sel_min, sel_max, resolved_opts
                        )
                    return f"Updated '{existing_obj.name}' ({sel_dim})"

                # Operator cancelled (e.g. poll failure, Edit Mode, lock conflict): container stays untouched.
                err_msg = f"Refresh cancelled for '{existing_obj.name}'"
                if session is not None:
                    raise RuntimeError(err_msg)
                return err_msg

        payload = PendingSelectorApply(
            dimension=sel_dim,
            min_coord=sel_min,
            max_coord=sel_max,
            meshing_opts=resolved_opts,
            on_done=done_cb,
        )
        register_pending_selector_apply(NEW_CONTAINER_APPLY_KEY, payload)
        try:
            ret = bpy.ops.mozi.import_minecraft_save(
                "EXEC_DEFAULT",
                directory=str(resolved_dir),
                use_selector_ui=False,
                use_yefira_selection=False,
                dimension=sel_dim,
                min_coord=sel_min,
                max_coord=sel_max,
                run_async=True,
                **resolved_opts,
            )
        except Exception:
            clear_pending_selector_apply(NEW_CONTAINER_APPLY_KEY)
            raise

        if "RUNNING_MODAL" in ret:
            msg = f"Importing ({sel_dim})..."
            return AsyncApplyPending(msg) if session is not None else msg

        pop_pending_selector_apply(NEW_CONTAINER_APPLY_KEY)
        if "FINISHED" in ret:
            return f"Imported ({sel_dim})"

        err_msg = f"Import cancelled ({sel_dim})"
        if session is not None:
            raise RuntimeError(err_msg)
        return err_msg

    def _bind_session(session: Any) -> None:
        session_holder[0] = session

    _on_apply.bind_session = _bind_session  # type: ignore[attr-defined]
    return _on_apply
