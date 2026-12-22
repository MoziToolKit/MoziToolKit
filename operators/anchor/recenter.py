"""
Dual-mode World Anchor recentering engine ("Apply as Center").

Applies a new Minecraft world anchor (`mtk:anchor_world`) onto an MTK root container:
- `compensate_in_place=True`:
    Moves container `matrix_world` to the new anchor, shifts all MTK child meshes and
    companion voxel point clouds by `-delta_local` so they remain 100% visually stationary,
    and inverse-compensates non-MTK direct children (lights, cameras, props, rigs) via
    `child.matrix_parent_inverse = Translation(-delta_local) @ child.matrix_parent_inverse`
    so every scene asset retains its exact world transform and keyframes.
- `compensate_in_place=False`:
    Keeps container `matrix_world` stationary and shifts all MTK child meshes and companion
    point clouds by `-delta_local` so the new Minecraft world anchor sits at local `(0, 0, 0)`.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

import bpy
import numpy as np
from mathutils import Matrix, Vector

from ...bridge.meshing_options import (
    mc_to_blender_local,
    sanitize_origin_anchor,
    write_container_anchor,
)
from ...utils.world.regions import (
    is_anchor_helper,
    is_sub_container,
    iter_world_cloud_children,
    iter_world_mesh_children,
)
from .properties import resolve_effective_container_anchor

logger = logging.getLogger("MoziToolKit.Operators.Anchor.Recenter")


def _shift_mesh_vertices_inplace(mesh: Any, offset: Vector) -> int:
    """Translates all vertex coordinates of a Blender `Mesh` datablock by `offset` using NumPy."""
    verts = getattr(mesh, "vertices", None)
    if verts is None:
        return 0
    n = len(verts)
    if n == 0:
        return 0
    coords = np.empty(n * 3, dtype=np.float32)
    verts.foreach_get("co", coords)
    coords = coords.reshape((n, 3))
    coords[:, 0] += float(offset.x)
    coords[:, 1] += float(offset.y)
    coords[:, 2] += float(offset.z)
    verts.foreach_set("co", coords.ravel())
    if hasattr(mesh, "update"):
        mesh.update()
    return n


def collect_mtk_and_external_children(
    root_obj: bpy.types.Object,
) -> Tuple[List[bpy.types.Object], List[bpy.types.Object], List[bpy.types.Object]]:
    """
    Partitions descendants of `root_obj` into:
      - `mtk_meshes`: Unified or Region surface meshes belonging to this container
      - `mtk_clouds`: Unified or Region companion voxel point clouds
      - `non_mtk_children`: Direct children of `root_obj` placed by the user (lights, cameras, props)
    """
    mtk_meshes = list(iter_world_mesh_children(root_obj))
    mtk_clouds = list(iter_world_cloud_children(root_obj))
    mtk_ids = {id(o) for o in mtk_meshes} | {id(o) for o in mtk_clouds}

    non_mtk_children: List[bpy.types.Object] = []
    for child in list(getattr(root_obj, "children", ())):
        if id(child) in mtk_ids or is_sub_container(child) or is_anchor_helper(child):
            continue
        non_mtk_children.append(child)

    return mtk_meshes, mtk_clouds, non_mtk_children


def apply_anchor_as_center(
    root_obj: bpy.types.Object,
    new_anchor_mc: Tuple[float, float, float],
    *,
    compensate_in_place: bool = True,
    context: Optional[Any] = None,
    sync_session: Optional[Any] = None,
) -> Dict[str, Any]:
    """
    Commits `new_anchor_mc` as the authoritative `mtk:anchor_world` for `root_obj`.
    Returns a summary dictionary with `old_anchor`, `new_anchor`, `delta_local`,
    `shifted_meshes`, `shifted_clouds`, `compensated_children`, and `changed`.
    """
    if root_obj is None:
        raise ValueError("apply_anchor_as_center requires a valid MTK root container object")

    old_anchor = resolve_effective_container_anchor(root_obj)
    new_anchor = sanitize_origin_anchor(new_anchor_mc)

    delta_tuple = mc_to_blender_local(new_anchor, old_anchor)
    delta_local = Vector((float(delta_tuple[0]), float(delta_tuple[1]), float(delta_tuple[2])))
    neg_delta = -delta_local

    mtk_meshes, mtk_clouds, non_mtk_children = collect_mtk_and_external_children(root_obj)

    moved = delta_local.length > 1e-6
    shifted_meshes = 0
    shifted_clouds = 0
    compensated_children = 0

    if moved:
        # 1. Shift every unique MTK mesh & point-cloud datablock by `-delta_local`.
        seen_mesh_ids: set[int] = set()
        for m_obj in mtk_meshes:
            data = getattr(m_obj, "data", None)
            if data is not None and id(data) not in seen_mesh_ids:
                seen_mesh_ids.add(id(data))
                _shift_mesh_vertices_inplace(data, neg_delta)
                shifted_meshes += 1

        for c_obj in mtk_clouds:
            data = getattr(c_obj, "data", None)
            if data is not None and id(data) not in seen_mesh_ids:
                seen_mesh_ids.add(id(data))
                _shift_mesh_vertices_inplace(data, neg_delta)
                shifted_clouds += 1

        # 2. If compensating in place, shift container root to new anchor and inverse-compensate
        #    every non-MTK direct child's `matrix_parent_inverse` so world transforms & keyframes
        #    remain bit-exact (even under non-uniform scale or rotation).
        if compensate_in_place:
            t_delta = Matrix.Translation(delta_local)
            t_inv = Matrix.Translation(neg_delta)
            root_obj.matrix_world = root_obj.matrix_world @ t_delta
            for child in non_mtk_children:
                child.matrix_parent_inverse = t_inv @ child.matrix_parent_inverse
                compensated_children += 1

        # Flush depsgraph so world matrices reflect the updated transforms immediately.
        ctx = context or getattr(bpy, "context", None)
        if ctx is not None and getattr(ctx, "view_layer", None) is not None:
            try:
                ctx.view_layer.update()
            except Exception:
                pass

    # 3. Persist the new locked anchor across root, all MTK meshes, and all companion point clouds.
    all_mtk_targets = [root_obj] + mtk_meshes + mtk_clouds
    write_container_anchor(all_mtk_targets, new_anchor)

    anchor_list = [float(new_anchor[0]), float(new_anchor[1]), float(new_anchor[2])]
    for obj in all_mtk_targets:
        try:
            obj["mtk_origin_anchor"] = anchor_list
        except Exception:
            pass

    meshing_props = getattr(root_obj, "mozi_meshing", None)
    if meshing_props is not None:
        try:
            from ..mesh import meshing_props as _mp_mod

            prev_suppress = _mp_mod._SUPPRESS_UPDATE_CALLBACK
            _mp_mod._SUPPRESS_UPDATE_CALLBACK = True
            try:
                meshing_props.origin_anchor = new_anchor
            finally:
                _mp_mod._SUPPRESS_UPDATE_CALLBACK = prev_suppress
        except Exception as exc:
            logger.debug("Failed syncing mozi_meshing.origin_anchor on %s: %s", root_obj.name, exc)

    # 4. Keep any active Live Sync native session & world session cache aligned with the new anchor.
    container_type = str(root_obj.get("mtk:container_type") or "").upper() if hasattr(root_obj, "get") else ""
    if container_type == "SYNC" or (hasattr(root_obj, "get") and root_obj.get("mtk:is_yefira_world")):
        session = sync_session
        if session is None:
            try:
                from ...bridge.sync import get_sync_bridge_session
                from ..sync.properties import get_active_sync_container

                ctx = context or getattr(bpy, "context", None)
                scene = getattr(ctx, "scene", None) if ctx is not None else None
                active_sync = get_active_sync_container(scene) if scene is not None else None
                if active_sync is root_obj:
                    session = get_sync_bridge_session()
            except Exception:
                session = None
        if session is not None and hasattr(session, "set_origin_anchor"):
            try:
                session.set_origin_anchor(new_anchor)
            except Exception as exc:
                logger.debug("Failed updating Live Sync session anchor: %s", exc)

    try:
        from ...bridge.world.session import evict_world_session

        for key in (
            getattr(root_obj, "name", None),
            root_obj.get("mozi_save_uuid") if hasattr(root_obj, "get") else None,
            root_obj.get("mtk:container_id") if hasattr(root_obj, "get") else None,
        ):
            if isinstance(key, str) and key:
                evict_world_session(key)
    except Exception:
        pass

    try:
        from ...bridge.selector import notify_selector_host_state_changed

        notify_selector_host_state_changed(immediate=True)
    except Exception:
        pass

    return {
        "old_anchor": old_anchor,
        "new_anchor": new_anchor,
        "delta_local": (float(delta_local.x), float(delta_local.y), float(delta_local.z)),
        "shifted_meshes": shifted_meshes,
        "shifted_clouds": shifted_clouds,
        "compensated_children": compensated_children,
        "compensate_in_place": bool(compensate_in_place),
        "changed": moved,
    }
