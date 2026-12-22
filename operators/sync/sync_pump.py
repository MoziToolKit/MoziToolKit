"""
Live Sync main-thread event pump, timer scheduler, and viewport mesh dispatch.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import logging
import sys
import time
from typing import Any, Deque, Dict, List, Optional, Set, Tuple

import bpy

from ...bridge.network import is_online_access_allowed
from ...bridge.sync import get_sync_bridge_session
from ...i18n import tr
from ...utils.world.sync_container import (
    _safe_get_custom_prop,
    _safe_set_custom_prop,
    get_or_create_world_container,
    get_or_create_world_mesh_object,
    resolve_world_root_object,
    update_world_mesh,
)
from .progress_state import (
    close_progress_reporter,
    finish_progress_message,
    get_progress_reporter,
    has_active_progress_reporter,
)
from .properties import (
    get_active_sync_container,
    set_active_sync_container,
)

logger = logging.getLogger("MoziToolKit.Sync.Pump")

_timer_registered = False
_pending_cloud_sync_time = None


def _get_pump_delegate(name: str, default: Any) -> Any:
    from ...bridge.prefs import resolve_extension_module

    mod = resolve_extension_module("operators.sync.op_sync_connect")
    if mod is not None:
        val = getattr(mod, name, None)
        if val is not None:
            return val
    return default


def _get_pending_cloud_sync_time() -> Optional[float]:
    from ...bridge.prefs import resolve_extension_module

    mod = resolve_extension_module("operators.sync.op_sync_connect")
    if mod is not None and hasattr(mod, "_pending_cloud_sync_time"):
        return getattr(mod, "_pending_cloud_sync_time")
    return _pending_cloud_sync_time


def _set_pending_cloud_sync_time(val: Optional[float]) -> None:
    global _pending_cloud_sync_time
    _pending_cloud_sync_time = val
    from ...bridge.prefs import resolve_extension_module

    mod = resolve_extension_module("operators.sync.op_sync_connect")
    if mod is not None:
        setattr(mod, "_pending_cloud_sync_time", val)


def is_sync_timer_running() -> bool:
    """Checks whether the Live Sync polling timer is currently active."""
    return bpy is not None and hasattr(bpy.app, "timers") and bpy.app.timers.is_registered(_sync_timer_tick)


def start_sync_timer() -> None:
    """Safely registers the main-thread sync polling timer if not already running."""
    global _timer_registered
    if bpy is not None and hasattr(bpy.app, "timers"):
        if not bpy.app.timers.is_registered(_sync_timer_tick):
            bpy.app.timers.register(_sync_timer_tick, first_interval=0.016)
    _timer_registered = True


def stop_sync_timer() -> None:
    """Safely unregisters and cancels the main-thread sync polling timer and pending progress reporters."""
    global _timer_registered, _pending_cloud_sync_time
    if bpy is not None and hasattr(bpy.app, "timers"):
        if bpy.app.timers.is_registered(_sync_timer_tick):
            try:
                bpy.app.timers.unregister(_sync_timer_tick)
            except Exception as e:
                logger.debug("Failed to unregister sync timer: %s", e)
    _REGION_PUMP.reset()
    _set_pending_cloud_sync_time(None)
    _timer_registered = False
    close_progress_reporter()


def _register_sync_biome_storage(active_container: Any, storage: Any, context_label: str) -> None:
    """Registers live-sync VoxelStorage under container/mesh keys for biome panel updates."""
    try:
        from ...utils.materials.biome.updater import (
            mark_world_biome,
            register_object_storage,
        )

        if mark_world_biome is None:
            return
        container_name = getattr(active_container, "name", "")
        if isinstance(container_name, str) and container_name:
            register_object_storage(container_name, storage)
            register_object_storage(f"{container_name}_Mesh", storage)
        container_id = active_container.get("mtk:container_id") if hasattr(active_container, "get") else None
        if isinstance(container_id, str) and container_id:
            register_object_storage(container_id, storage)
        mark_world_biome(active_container, storage)
    except Exception as e:
        logger.debug("Failed registering/marking biome storage on %s: %s", context_label, e)


def _get_active_props(context: Optional[bpy.types.Context] = None, root_container: Optional[bpy.types.Object] = None) -> Optional[bpy.types.PropertyGroup]:
    """Resolves active live sync properties bound to container or scene."""
    if root_container is not None and hasattr(root_container, "mozi_sync"):
        return root_container.mozi_sync
    ctx = context or getattr(bpy, "context", None)
    if ctx:
        scene = getattr(ctx, "scene", None)
        active_container = get_active_sync_container(scene)
        if active_container and hasattr(active_container, "mozi_sync"):
            return active_container.mozi_sync
        active_obj = getattr(ctx, "active_object", None)
        if active_obj:
            resolved = resolve_world_root_object(active_obj)
            if resolved and hasattr(resolved, "mozi_sync"):
                return resolved.mozi_sync
        if scene and hasattr(scene, "mozi_sync"):
            return scene.mozi_sync
    return None


@dataclass
class LiveRegionPumpState:
    """Encapsulated frame-budgeted Live Sync region mesh & point cloud ingestion state."""

    mesh_queue: Dict[Any, Any] = field(default_factory=dict)
    cloud_queue: Deque[Tuple[int, int]] = field(default_factory=deque)
    dirty_cloud_coords: Set[Tuple[int, int]] = field(default_factory=set)
    full_cloud_sync_needed: bool = False
    region_chunks: int = 0
    generation: int = 0
    full_sync_seen: Optional[Set[Tuple[int, int]]] = None
    needs_prune: bool = False
    frame_budget_sec: float = 0.012

    def reset(self) -> None:
        self.mesh_queue.clear()
        self.cloud_queue.clear()
        self.dirty_cloud_coords.clear()
        self.full_cloud_sync_needed = False
        self.region_chunks = 0
        self.generation = 0
        self.full_sync_seen = None
        self.needs_prune = False

    def mark_sections_dirty_for_cloud(self, section_coords: Any, rc: int) -> None:
        if rc < 1 or not section_coords:
            return
        rc_i = int(rc)
        for sec in section_coords:
            try:
                sx, _sy, sz = int(sec[0]), int(sec[1]), int(sec[2])
                self.dirty_cloud_coords.add((sx // rc_i, sz // rc_i))
            except (TypeError, ValueError, IndexError):
                continue

    def enqueue_region_batch(
        self,
        active_container: Any,
        regions_dict: Dict[Any, Any],
        rc: int,
        generation: int,
        is_full_sync: bool,
    ) -> None:
        if is_full_sync:
            self.mesh_queue.clear()
            self.dirty_cloud_coords.clear()
            self.full_cloud_sync_needed = True
            self.full_sync_seen = {
                (int(c[0]), int(c[1]))
                for c, m in regions_dict.items()
                if m is not None and getattr(m, "vertex_count", 0) > 0
            }
            self.needs_prune = False
            from ...utils.world.regions import clear_flat_unified_children
            clear_flat_unified_children(active_container, clear_meshes=True, clear_clouds=False)
        else:
            if self.full_sync_seen is not None:
                for c, m in regions_dict.items():
                    coord_key = (int(c[0]), int(c[1]))
                    if m is not None and getattr(m, "vertex_count", 0) > 0:
                        self.full_sync_seen.add(coord_key)
                    else:
                        self.full_sync_seen.discard(coord_key)
            for c in regions_dict.keys():
                self.dirty_cloud_coords.add((int(c[0]), int(c[1])))
        self.region_chunks = rc
        self.generation = generation
        for coord, mesh_opt in regions_dict.items():
            self.mesh_queue[coord] = mesh_opt

    def enqueue_cloud_sync(self, active_container: Any, session: Any, rc: int) -> None:
        from ...utils.world.regions import (
            clear_flat_unified_children,
            get_region_coord,
            iter_world_cloud_children,
            prune_stale_regions,
        )

        clear_flat_unified_children(active_container, clear_meshes=False, clear_clouds=True)
        active_coords = [(int(c[0]), int(c[1])) for c in session.active_regions(int(rc))]
        active_set = set(active_coords)
        prune_stale_regions(active_container, active_set, prune_meshes=False, prune_clouds=True)

        if self.full_cloud_sync_needed:
            target_coords = active_coords
            self.full_cloud_sync_needed = False
            self.dirty_cloud_coords.clear()
        else:
            existing_cloud_coords = {
                coord
                for obj in iter_world_cloud_children(active_container)
                if (coord := get_region_coord(obj)) is not None
            }
            missing_coords = active_set - existing_cloud_coords
            needed = (self.dirty_cloud_coords & active_set) | missing_coords
            target_coords = [c for c in active_coords if c in needed]
            self.dirty_cloud_coords.clear()

        # Keep still-queued active coords so rapid back-to-back updates never drop earlier dirty regions.
        retained = [c for c in self.cloud_queue if c in active_set]
        queued_set = set(retained)
        for c in target_coords:
            if c not in queued_set:
                retained.append(c)
                queued_set.add(c)
        self.cloud_queue = deque(retained)


_REGION_PUMP = LiveRegionPumpState()


def _sync_timer_tick() -> Optional[float]:
    """
    Main-thread non-blocking timer polling events from native libmtk engine
    and updating the Blender viewport world mesh of the active bound container.
    """
    global _pending_cloud_sync_time
    get_session_fn = _get_pump_delegate("get_sync_bridge_session", get_sync_bridge_session)
    session = get_session_fn()

    scene = getattr(bpy.context, "scene", None) if bpy.context else None
    get_active_container_fn = _get_pump_delegate("get_active_sync_container", get_active_sync_container)
    active_container = get_active_container_fn(scene) if scene is not None else None
    active_props = getattr(active_container, "mozi_sync", None) if active_container is not None else None
    curr_url = getattr(session, "current_url", "") or ""
    is_ipc_session = curr_url.startswith("ipc://") or (
        not curr_url.startswith(("ws://", "wss://"))
        and getattr(active_props, "sync_mode", "REMOTE_WS") == "LOCAL_IPC"
    )

    if not is_ipc_session and not is_online_access_allowed():
        if session is not None and getattr(session, "is_active", False):
            try:
                session.stop()
            except Exception as e:
                logger.debug("Failed stopping session when online access disabled: %s", e)

        props = active_props
        scene_props = getattr(scene, "mozi_sync", None) if scene is not None else None
        for target_props in (props, scene_props):
            if target_props is None:
                continue
            if hasattr(target_props, "is_connected"):
                target_props.is_connected = False
            if hasattr(target_props, "is_streaming"):
                target_props.is_streaming = False
            if hasattr(target_props, "connection_status"):
                target_props.connection_status = "DISCONNECTED"
            if hasattr(target_props, "validation_info"):
                target_props.validation_info = tr("Network Access Disabled")

        close_progress_reporter()
        stop_fn = _get_pump_delegate("stop_sync_timer", stop_sync_timer)
        stop_fn()
        return None

    # Drain pending events BEFORE checking is_active. The terminal DISCONNECTED
    # event is queued just before the worker exits; checking is_active first would
    # discard it and leave the panel stuck showing "CONNECTED" while the native
    # session is already dead (clicking Refresh then reports "not connected").
    events = session.poll_events() if session is not None else []
    session_active = bool(session is not None and session.is_active)

    scene = getattr(bpy.context, "scene", None) if bpy.context else None
    get_active_container_fn = _get_pump_delegate("get_active_sync_container", get_active_sync_container)
    active_container = get_active_container_fn(scene)
    if not active_container:
        get_or_create_container_fn = _get_pump_delegate("get_or_create_world_container", get_or_create_world_container)
        active_container = get_or_create_container_fn(bpy.context)
        set_active_container_fn = _get_pump_delegate("set_active_sync_container", set_active_sync_container)
        set_active_container_fn(scene, active_container)

    get_active_props_fn = _get_pump_delegate("_get_active_props", _get_active_props)
    props = getattr(active_container, "mozi_sync", None) or get_active_props_fn(bpy.context, active_container)
    scene_props = getattr(scene, "mozi_sync", None) if scene else None

    def _sync_prop(name: str, val: Any) -> None:
        if props and hasattr(props, name):
            setattr(props, name, val)
        if scene_props and hasattr(scene_props, name):
            setattr(scene_props, name, val)

    latest_world_mesh = None
    latest_generation = 0
    latest_region_batch = None
    needs_voxel_sync = False
    terminal_status: Optional[str] = None

    for ev in events:
        ev_type = ev.get("type")
        if not ev_type:
            continue

        if ev_type == "WORLD_MESH_READY":
            # Coalesce: only keep newest mesh to prevent Blender event queue choke and OOM
            latest_world_mesh = ev.get("mesh")
            latest_generation = ev.get("generation", 0)
            continue

        if ev_type == "REGION_MESHES_READY":
            # Rust `poll_events_coalesced()` already coalesces RegionMeshesReady batches per tick.
            latest_region_batch = {
                "region_chunks": int(ev.get("region_chunks", 0) or 0),
                "is_full_sync": bool(ev.get("is_full_sync", False)),
                "generation": int(ev.get("generation", 0) or 0),
                "regions": dict(ev.get("regions") or {}),
            }
            continue

        if ev_type == "STATUS_CHANGE":
            status = ev.get("status", "DISCONNECTED")
            _sync_prop("connection_status", status)
            if status == "CONNECTED":
                _sync_prop("validation_info", "Connected to Live Sync")
            elif status.startswith("DISCONNECTED"):
                terminal_status = status
                _sync_prop("is_streaming", False)
                _sync_prop("validation_info", status)
                close_progress_reporter()
            # Intermediate statuses (CONNECTING/RECONNECTING/transport errors) are
            # surfaced by connection_status but must not be treated as "disconnected".

        elif ev_type == "SELECTION_UPDATED":
            _sync_prop("has_selection", True)
            _sync_prop("min_x", ev.get("min_x", 0))
            _sync_prop("min_y", ev.get("min_y", 0))
            _sync_prop("min_z", ev.get("min_z", 0))
            sx = ev.get("size_x", 0)
            sy = ev.get("size_y", 0)
            sz = ev.get("size_z", 0)
            _sync_prop("size_x", sx)
            _sync_prop("size_y", sy)
            _sync_prop("size_z", sz)
            _sync_prop("total_blocks", sx * sy * sz)

        elif ev_type == "HANDSHAKE":
            epoch = ev.get("epoch", 0)
            seq = ev.get("sequence", 0)
            decision = ev.get("decision", 2)
            dimension = ev.get("dimension", "minecraft:overworld")
            _sync_prop("dimension", dimension)
            _sync_prop("validation_info", f"Sync Handshake: decision={decision}, epoch={epoch}, seq={seq}")
            if ev.get("decision_code") == 0 or decision == "VERIFIED_SKIP_REBUILD":
                _sync_prop("sync_verified", True)
                _sync_prop("validation_info", "0ms Instant Reconnect Verified: 100% in sync with scene")
                _sync_prop("is_streaming", False)
                close_progress_reporter()

        elif ev_type == "DELTA_APPLIED":
            cnt = ev.get("change_count", 0)
            _sync_prop("last_update_info", f"Delta Applied: {cnt} block modification(s)")

            # Add to history
            if props:
                item = props.delta_history.add()
                item.pos_str = f"Delta #{len(props.delta_history)}"
                item.block_state = f"{cnt} blocks modified"
                item.time_str = time.strftime("%H:%M:%S")
                if len(props.delta_history) > 50:
                    props.delta_history.remove(0)

            # Track affected regions for incremental debounced point cloud sync
            rc_delta = _REGION_PUMP.region_chunks or int(getattr(session, "region_chunks", 0) or 0)
            if rc_delta >= 1:
                _REGION_PUMP.mark_sections_dirty_for_cloud(ev.get("affected_sections"), rc_delta)

            # Schedule debounced voxel point cloud synchronization (coalesce rapid block changes)
            _set_pending_cloud_sync_time(time.time() + 0.35)

        elif ev_type == "STREAM_PROGRESS":
            stage = ev.get("stage", "sync")
            tot = ev.get("total", 0)
            msg = ev.get("message", "")
            _sync_prop("is_streaming", True)
            _sync_prop("stream_stage", stage)

            # Rust owns the two-phase phase weighting; the host only displays it.
            normalized_curr = int(min(100.0, max(0.0, float(ev.get("percent", 0.0)))))
            _sync_prop("stream_progress_current", normalized_curr)
            _sync_prop("stream_progress_total", 100)
            _sync_prop("stream_message", msg)

            if tot > 0:
                stage_title = (
                    "Live Sync: Download" if stage == "sync_download"
                    else ("Live Sync: Mesh" if stage == "sync_meshing"
                    else ("Live Sync: Request" if stage == "sync_request"
                    else "Live Sync"))
                )
                get_progress_reporter(title=stage_title).update(normalized_curr, 100, message=msg)

        elif ev_type == "STREAM_FINISHED":
            needs_voxel_sync = True
            _set_pending_cloud_sync_time(None)
            built = ev.get("built_sections", 0)
            _sync_prop("last_update_info", f"Stream Complete ({built} active chunks)")
            _sync_prop("stream_progress_current", 100)
            _sync_prop("stream_progress_total", 100)
            _sync_prop("is_streaming", False)

        elif ev_type == "VERIFIED":
            is_ver = ev.get("is_verified", False)
            _sync_prop("sync_verified", is_ver)
            msg = ev.get("message", "")
            if is_ver:
                _sync_prop("validation_info", msg or "100% in sync with scene")
                _sync_prop("is_streaming", False)
                try:
                    storage = session.get_storage()
                    if storage is not None:
                        _register_sync_biome_storage(active_container, storage, "verified")
                except Exception as e:
                    logger.debug("Failed registering storage on verified: %s", e)
            else:
                _sync_prop("validation_info", f"Out of sync: {msg}" if msg else "Detected out-of-sync sections")

        elif ev_type == "WARNING":
            _sync_prop("validation_info", f"Warning: {ev.get('message', '')}")

        elif ev_type == "ERROR":
            message = ev.get("message", "")
            # Make the #1 failure mode actionable: the token field is not persisted
            # into .blend, so a blank field after reopening looks "identical".
            if "Authentication failed" in message:
                message = f"{message} (fill 'Auth Token' with the value of /yefira config token, then reconnect)"
            _sync_prop("validation_info", f"Error: {message}")
            _sync_prop("is_streaming", False)
            close_progress_reporter()

    # Authoritative connection state comes from the native session, never from a
    # string comparison against an intermediate status message.
    if session_active:
        native_status = getattr(session, "connection_status", "") or ""
        if isinstance(native_status, str) and native_status:
            _sync_prop("connection_status", native_status)
        _sync_prop("is_connected", bool(getattr(session, "is_connected", False)))

    if latest_region_batch is not None:
        curr_gen_raw = _safe_get_custom_prop(active_container, "mtk:client_generation", 0)
        curr_gen = int(curr_gen_raw) if isinstance(curr_gen_raw, (int, float)) else 0
        batch_gen = int(latest_region_batch["generation"])
        if batch_gen >= curr_gen:
            regions_dict = latest_region_batch["regions"]
            rc = int(latest_region_batch["region_chunks"])
            is_full = bool(latest_region_batch["is_full_sync"])

            for m in regions_dict.values():
                if m is not None and getattr(m, "profile", None) is not None:
                    try:
                        from ...bridge.diagnostics import record_operation_profile
                        record_operation_profile("Live Sync Region", m.profile)
                    except Exception:
                        pass
                    break

            _REGION_PUMP.enqueue_region_batch(active_container, regions_dict, rc, batch_gen, is_full)

    if needs_voxel_sync:
        rc_now = _REGION_PUMP.region_chunks or int(getattr(session, "region_chunks", 0) or 0)
        if rc_now >= 1 or _REGION_PUMP.full_sync_seen is not None:
            _REGION_PUMP.needs_prune = True

    if _REGION_PUMP.mesh_queue:
        try:
            from ...bridge.world import resolve_dynamic_entity_slots
            from ...utils.world.assembler import persist_dynamic_entity_slots, read_persisted_dynamic_entity_slots
            from ...utils.world.regions import ingest_single_region, iter_world_mesh_children
            from ...utils.mesh.ownership import ORIGIN_SYNC_WORLD

            rc = _REGION_PUMP.region_chunks or int(getattr(session, "region_chunks", 4) or 4)
            expected_fp = getattr(session, "manifest_fingerprint", None)
            budget_sec = _REGION_PUMP.frame_budget_sec
            t_budget = time.perf_counter()
            total_inject_ms = 0.0
            total_mat_ms = 0.0
            total_updated_verts = 0
            total_updated_cnt = 0
            did_ingest = False
            accumulated_slots: Dict[str, Tuple[int, int]] = (
                read_persisted_dynamic_entity_slots(active_container) or {}
            )
            session_slots = resolve_dynamic_entity_slots(None, session)
            if session_slots:
                accumulated_slots.update(session_slots)

            from ...bridge.meshing_options import read_container_anchor, write_container_anchor
            locked_anchor = read_container_anchor(active_container)

            while _REGION_PUMP.mesh_queue:
                coord = next(iter(_REGION_PUMP.mesh_queue))
                mesh_opt = _REGION_PUMP.mesh_queue.pop(coord)
                rx_i, rz_i = int(coord[0]), int(coord[1])
                step = ingest_single_region(
                    active_container,
                    rx_i,
                    rz_i,
                    mesh_data=mesh_opt,
                    sync_mesh=True,
                    sync_point_cloud=False,
                    atlas=getattr(session, "atlas", None),
                    session=session,
                    geometry_origin=ORIGIN_SYNC_WORLD,
                    container_type="SYNC",
                    clean_unused_slots=False,
                    expected_fingerprint=expected_fp,
                )
                if locked_anchor is not None and step.get("mesh_obj") is not None:
                    write_container_anchor([step["mesh_obj"]], locked_anchor)
                item_slots = resolve_dynamic_entity_slots(mesh_opt)
                if item_slots:
                    accumulated_slots.update(item_slots)
                if accumulated_slots:
                    persist_dynamic_entity_slots(
                        [active_container, step.get("mesh_obj")],
                        accumulated_slots,
                    )
                did_ingest = True
                total_inject_ms += step["inject_ms"]
                total_mat_ms += step["materials_ms"]
                total_updated_verts += step["updated_verts"]
                if step["mesh_obj"] is not None:
                    total_updated_cnt += 1
                if (time.perf_counter() - t_budget) >= budget_sec:
                    break

            last_res = None
            if did_ingest:
                all_meshes = iter_world_mesh_children(active_container)
                last_res = {
                    "region_count": len(all_meshes),
                    "vertex_count": sum(len(m.data.vertices) for m in all_meshes if getattr(m, "data", None)),
                    "face_count": sum(len(m.data.polygons) for m in all_meshes if getattr(m, "data", None)),
                }

            if last_res is not None:
                try:
                    from ...bridge.diagnostics import append_stage_to_last_profile
                    from ...bridge.mesh import get_last_injection_sub_stages
                    append_stage_to_last_profile(
                        "blender_mesh_injection",
                        total_inject_ms,
                        total_updated_verts,
                        sub_stages=get_last_injection_sub_stages(),
                    )
                    append_stage_to_last_profile(
                        "blender_material_binding",
                        total_mat_ms,
                        total_updated_cnt,
                    )
                except Exception:
                    pass

                _safe_set_custom_prop(active_container, "mtk:client_generation", _REGION_PUMP.generation)
                _safe_set_custom_prop(active_container, "mtk_region_chunks", str(rc))
                try:
                    from ..mesh.meshing_props import ensure_object_meshing_props_initialized
                    from ...utils.system import get_prefs

                    ensure_object_meshing_props_initialized(
                        active_container,
                        prefs=get_prefs(bpy.context) if bpy.context else None,
                    )
                except Exception:
                    pass
                v_count = last_res["vertex_count"]
                f_count = last_res["face_count"]
                _sync_prop("point_count", v_count)
                _sync_prop("faces_count", f_count)
                remaining = len(_REGION_PUMP.mesh_queue)
                if remaining > 0:
                    _sync_prop(
                        "last_update_info",
                        f"Streaming regions ({last_res['region_count']} loaded, {remaining} queued)...",
                    )
                else:
                    _sync_prop(
                        "last_update_info",
                        f"Updated {total_updated_cnt}/{last_res['region_count']} region(s): {v_count:,} v, {f_count:,} f",
                    )
                    _sync_prop("is_streaming", False)
                    finish_progress_message(f"Regions ready ({last_res['region_count']} regions, {f_count:,} f)")
                    close_progress_reporter(delay_sec=1.5)

            if needs_voxel_sync:
                try:
                    _REGION_PUMP.enqueue_cloud_sync(active_container, session, rc)
                    storage = session.get_storage()
                    if storage is not None:
                        _register_sync_biome_storage(active_container, storage, "stream finished")
                except Exception as exc:
                    logger.debug("Failed queuing Live Sync region point clouds: %s", exc)
        except Exception as e:
            logger.error("Failed to inject RegionMeshes into Blender for container '%s': %s", active_container.name, e)
            _REGION_PUMP.mesh_queue.clear()
            close_progress_reporter(delay_sec=1.5)
    elif latest_world_mesh is not None:
        try:
            curr_gen_raw = _safe_get_custom_prop(active_container, "mtk:client_generation", 0)
            if isinstance(curr_gen_raw, (int, float)):
                curr_gen = int(curr_gen_raw)
            elif isinstance(curr_gen_raw, str):
                try:
                    curr_gen = int(curr_gen_raw)
                except ValueError:
                    curr_gen = 0
            else:
                curr_gen = 0
            if latest_generation >= curr_gen:
                if getattr(latest_world_mesh, "profile", None) is not None:
                    try:
                        from ...bridge.diagnostics import record_operation_profile
                        record_operation_profile("Live Sync Mesh", latest_world_mesh.profile)
                    except Exception:
                        pass
                from ...utils.world.regions import clear_region_groups
                clear_region_groups(active_container, clear_meshes=True, clear_clouds=needs_voxel_sync)
                get_mesh_obj_fn = _get_pump_delegate("get_or_create_world_mesh_object", get_or_create_world_mesh_object)
                world_obj = get_mesh_obj_fn(bpy.context, root_container=active_container)
                # Delta updates deliberately avoid copying the native storage; the
                # initial baseline/point-cloud sync registers it for biome re-tints.
                storage = session.get_storage() if needs_voxel_sync else None
                update_mesh_fn = _get_pump_delegate("update_world_mesh", update_world_mesh)
                v_count, f_count = update_mesh_fn(
                    world_obj,
                    latest_world_mesh,
                    skip_string_attributes=True,
                    storage=storage,
                    sync_point_cloud=needs_voxel_sync,
                    atlas=getattr(session, "atlas", None),
                    session=session,
                )
                _safe_set_custom_prop(active_container, "mtk:client_generation", latest_generation)
                _sync_prop("point_count", v_count)
                _sync_prop("faces_count", f_count)
                _sync_prop("last_update_info", f"World Mesh updated: {v_count:,} vertices, {f_count:,} faces")
                _sync_prop("is_streaming", False)

                finish_progress_message(f"Mesh ready ({v_count:,} v, {f_count:,} f)")
            else:
                logger.debug("Skipping stale world mesh generation %s < %s", latest_generation, curr_gen)
        except Exception as e:
            logger.error("Failed to inject WorldMesh into Blender for container '%s': %s", active_container.name, e)
        finally:
            close_progress_reporter(delay_sec=1.5)
    elif needs_voxel_sync:
        try:
            rc = getattr(session, "region_chunks", 0) or 0
            if rc >= 1:
                _REGION_PUMP.enqueue_cloud_sync(active_container, session, rc)
            storage = session.get_storage()
            if storage is not None:
                if rc < 1:
                    try:
                        from ...bridge.meshing_options import read_container_anchor
                        from ...utils.point_cloud import ensure_voxel_child_cloud
                        sync_anchor = read_container_anchor(active_container)
                        if sync_anchor is None and hasattr(session, "resolved_origin_anchor"):
                            sync_anchor = session.resolved_origin_anchor()
                        ensure_voxel_child_cloud(active_container, storage=storage, origin_anchor=sync_anchor, initial_hidden=True)
                    except Exception as e:
                        logger.debug("Failed ensuring voxel child cloud on stream finished: %s", e)

                # Cache the storage under the container/mesh names so the biome
                # panel can restore WORLD even if the initial mesh event arrived
                # before this STREAM_FINISHED event.
                _register_sync_biome_storage(active_container, storage, "stream finished")

        except Exception as e:
            logger.debug("Failed syncing voxel cloud on event: %s", e)
        finally:
            if has_active_progress_reporter():
                close_progress_reporter(delay_sec=1.5)

    # Prune out-of-selection region meshes & clouds once the baseline region queue has drained
    # (runs both when STREAM_FINISHED arrives on the same tick as the last region batch and
    # when STREAM_FINISHED arrives on a subsequent tick after the queue is already empty).
    if not _REGION_PUMP.mesh_queue and _REGION_PUMP.needs_prune and active_container is not None:
        try:
            from ...utils.world.regions import iter_world_mesh_children, prune_stale_regions

            rc_prune = _REGION_PUMP.region_chunks or int(getattr(session, "region_chunks", 0) or 0)
            storage_coords: Optional[set[tuple[int, int]]] = None
            if rc_prune >= 1 and session is not None and hasattr(session, "active_regions"):
                try:
                    raw_coords = session.active_regions(rc_prune)
                    storage_coords = {(int(c[0]), int(c[1])) for c in raw_coords}
                except Exception:
                    storage_coords = None

            if storage_coords is not None and _REGION_PUMP.full_sync_seen is not None:
                mesh_active_coords: Optional[set[tuple[int, int]]] = storage_coords & _REGION_PUMP.full_sync_seen
                cloud_active_coords: Optional[set[tuple[int, int]]] = storage_coords
            elif storage_coords is not None:
                mesh_active_coords = storage_coords
                cloud_active_coords = storage_coords
            elif _REGION_PUMP.full_sync_seen is not None:
                mesh_active_coords = set(_REGION_PUMP.full_sync_seen)
                cloud_active_coords = set(_REGION_PUMP.full_sync_seen)
            else:
                mesh_active_coords = None
                cloud_active_coords = None

            removed = 0
            if mesh_active_coords is not None:
                removed += prune_stale_regions(
                    active_container,
                    mesh_active_coords,
                    prune_meshes=True,
                    prune_clouds=False,
                )
            if cloud_active_coords is not None:
                removed += prune_stale_regions(
                    active_container,
                    cloud_active_coords,
                    prune_meshes=False,
                    prune_clouds=True,
                )
                if removed > 0:
                    all_meshes = iter_world_mesh_children(active_container)
                    v_count = sum(len(m.data.vertices) for m in all_meshes if getattr(m, "data", None))
                    f_count = sum(len(m.data.polygons) for m in all_meshes if getattr(m, "data", None))
                    _sync_prop("point_count", v_count)
                    _sync_prop("faces_count", f_count)
                    logger.debug(
                        "Pruned %d out-of-selection sync region object(s) from '%s'",
                        removed,
                        active_container.name,
                    )
        except Exception as exc:
            logger.warning("Failed pruning stale sync region objects: %s", exc)
        _REGION_PUMP.full_sync_seen = None
        _REGION_PUMP.needs_prune = False

    # Frame-budgeted progressive point cloud ingestion for Live Sync (prevents freezing
    # Blender when syncing 35+ region point clouds on STREAM_FINISHED or delta updates).
    if not _REGION_PUMP.mesh_queue and _REGION_PUMP.cloud_queue and active_container is not None and session is not None:
        try:
            from ...bridge.world import resolve_dynamic_entity_slots
            from ...utils.world.assembler import persist_dynamic_entity_slots, read_persisted_dynamic_entity_slots
            from ...utils.world.regions import ingest_single_region
            from ...utils.mesh.ownership import ORIGIN_SYNC_WORLD

            rc_cloud = _REGION_PUMP.region_chunks or int(getattr(session, "region_chunks", 4) or 4)
            cloud_slots = resolve_dynamic_entity_slots(None, session) or read_persisted_dynamic_entity_slots(active_container)
            from ...bridge.meshing_options import read_container_anchor, write_container_anchor
            locked_anchor = read_container_anchor(active_container)
            t_cloud_budget = time.perf_counter()
            while _REGION_PUMP.cloud_queue:
                rx, rz = _REGION_PUMP.cloud_queue.popleft()
                c_data = session.extract_region_point_cloud(rx, rz, rc_cloud)
                step = ingest_single_region(
                    active_container,
                    rx,
                    rz,
                    cloud_data=c_data,
                    sync_mesh=False,
                    sync_point_cloud=True,
                    geometry_origin=ORIGIN_SYNC_WORLD,
                    initial_cloud_hidden=True,
                )
                if cloud_slots and step.get("cloud_obj") is not None:
                    persist_dynamic_entity_slots([step["cloud_obj"]], cloud_slots)
                if locked_anchor is not None and step.get("cloud_obj") is not None:
                    write_container_anchor([step["cloud_obj"]], locked_anchor)
                if (time.perf_counter() - t_cloud_budget) >= _REGION_PUMP.frame_budget_sec:
                    break
        except Exception as exc:
            logger.debug("Failed progressive Live Sync region cloud tick: %s", exc)
            _REGION_PUMP.cloud_queue.clear()

    if needs_voxel_sync and active_container is not None and session is not None:
        try:
            s_uuid = getattr(session, "server_uuid", "") or ""
            s_hash = getattr(session, "state_hash", 0) or 0
            if s_uuid and s_hash != 0:
                _safe_set_custom_prop(active_container, "mtk_sync_server_uuid", s_uuid)
                _safe_set_custom_prop(active_container, "mtk_sync_epoch", int(getattr(session, "current_epoch", 0)))
                _safe_set_custom_prop(active_container, "mtk_sync_sequence", int(getattr(session, "current_sequence", 0)))
                _safe_set_custom_prop(active_container, "mtk_sync_state_hash", f"0x{s_hash:016x}")
                _safe_set_custom_prop(
                    active_container,
                    "mtk_sync_dimension",
                    getattr(props, "dimension", "minecraft:overworld") or "minecraft:overworld",
                )
                _safe_set_custom_prop(
                    active_container,
                    "mtk_sync_bounds",
                    [
                        int(getattr(props, "min_x", 0)),
                        int(getattr(props, "min_y", 0)),
                        int(getattr(props, "min_z", 0)),
                        int(getattr(props, "size_x", 0)),
                        int(getattr(props, "size_y", 0)),
                        int(getattr(props, "size_z", 0)),
                    ],
                )
                # Freeze the resolved world anchor on first baseline so subsequent Live Sync
                # selection resizes never shift the mesh and reuse cached sections.
                try:
                    from ...bridge.meshing_options import read_container_anchor, write_container_anchor
                    from ...utils.world.regions import iter_world_cloud_children, iter_world_mesh_children

                    locked = read_container_anchor(active_container)
                    if locked is None and hasattr(session, "resolved_origin_anchor"):
                        locked = session.resolved_origin_anchor()
                    if locked is not None:
                        write_container_anchor(
                            [active_container]
                            + list(iter_world_mesh_children(active_container))
                            + list(iter_world_cloud_children(active_container)),
                            locked,
                        )
                        if hasattr(session, "origin_anchor") and session.origin_anchor is None and hasattr(session, "set_origin_anchor"):
                            session.set_origin_anchor(locked)
                except Exception as anchor_exc:
                    logger.debug("Failed locking Live Sync anchor on '%s': %s", active_container.name, anchor_exc)
                logger.info("Persisted sync session state for container '%s' (hash: 0x%016x)", active_container.name, s_hash)
        except Exception as e:
            logger.debug("Failed persisting sync session state: %s", e)

    # Check debounced point cloud sync (only update if storage is fully populated to avoid wiping existing cloud)
    p_time = _get_pending_cloud_sync_time()
    if p_time is not None and time.time() >= p_time:
        _set_pending_cloud_sync_time(None)
        try:
            storage = session.get_storage()
            non_empty_count = getattr(props, "non_empty_sections", 0) if props else 0
            if storage is not None and hasattr(storage, "get_all_non_empty_sections"):
                storage_non_empty = len(storage.get_all_non_empty_sections())
                # Safety barrier: Do NOT overwrite an existing large point cloud if in-memory storage is sparse/unpopulated
                if storage_non_empty > 0 and (non_empty_count == 0 or storage_non_empty >= non_empty_count):
                    rc = getattr(session, "region_chunks", 0) or 0
                    if rc >= 1:
                        _REGION_PUMP.enqueue_cloud_sync(active_container, session, rc)
                    else:
                        from ...bridge.meshing_options import read_container_anchor
                        from ...utils.point_cloud import ensure_voxel_child_cloud
                        sync_anchor = read_container_anchor(active_container)
                        if sync_anchor is None and hasattr(session, "resolved_origin_anchor"):
                            sync_anchor = session.resolved_origin_anchor()
                        ensure_voxel_child_cloud(active_container, storage=storage, origin_anchor=sync_anchor, initial_hidden=True)
                    _safe_set_custom_prop(active_container, "mtk_sync_sequence", int(getattr(session, "current_sequence", 0)))
                    s_hash = getattr(session, "state_hash", 0) or 0
                    if s_hash != 0:
                        _safe_set_custom_prop(active_container, "mtk_sync_state_hash", f"0x{s_hash:016x}")
                    logger.debug("Debounced voxel child cloud updated successfully")
                else:
                    logger.debug("Skipping point cloud sync: sparse storage (%s/%s sections)", storage_non_empty, non_empty_count)
        except Exception as e:
            logger.debug("Failed debounced voxel cloud sync: %s", e)

    # If the session ended (fatal disconnect or explicit stop), clear stale UI state
    # and unregister the timer cleanly. This runs after event processing so the final
    # DISCONNECTED event can never be lost.
    if not session_active:
        close_progress_reporter()
        _sync_prop("is_connected", False)
        _sync_prop("connection_status", "DISCONNECTED")
        _sync_prop("is_streaming", False)
        if terminal_status:
            _sync_prop("validation_info", terminal_status)
        else:
            last_err = getattr(session, "last_error", "") if session is not None else ""
            _sync_prop("validation_info", last_err or "Disconnected")
        stop_fn = _get_pump_delegate("stop_sync_timer", stop_sync_timer)
        stop_fn()
        return None

    return 0.016  # ~60 fps poll interval
