"""
Frame-Budgeted Progressive Region Streamer for Blender (SSOT).

Consumes a Rust `RegionStreamTask` (bounded backpressure channel) inside a `bpy.app.timers`
pump with a configurable per-frame budget (~12ms) so regions appear progressively in the
viewport without freezing the UI, while capping peak RAM to a few regions in flight.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import bpy

from ...bridge.mesh import inject_mesh_data
from ...bridge.point_cloud import inject_voxel_point_cloud
from ...bridge.world import resolve_dynamic_entity_atlases
from ..materials.builder.world_binding import ensure_world_materials
from ..point_cloud.dirty_tracker import mark_cloud_clean, suppress_cloud_dirty_tracking
from ..point_cloud.hierarchy import setup_voxel_mask_modifier
from ..progress import BlenderProgressReporter
from .regions import (
    ROLE_CLOUD_GROUP,
    ROLE_MESH_GROUP,
    clear_flat_unified_children,
    find_group_empty,
    get_or_create_region_cloud,
    get_or_create_region_mesh,
    get_region_coord,
    iter_world_mesh_children,
    remove_object_and_data,
)

logger = logging.getLogger("MoziToolKit.World.Streamer")

DEFAULT_FRAME_BUDGET_MS = 12.0
_ACTIVE_STREAMERS: Dict[str, "RegionStreamSession"] = {}


class RegionStreamSession:
    """Drives progressive frame-budgeted ingestion of a `RegionStreamTask` into Blender."""

    def __init__(
        self,
        root: Any,
        stream_task: Any,
        region_chunks: int,
        *,
        prefs: Optional[Any] = None,
        atlas: Optional[Any] = None,
        dynamic_entity_atlases: Optional[Any] = None,
        collection: Optional[Any] = None,
        geometry_origin: Optional[str] = None,
        container_type: str = "SAVE",
        sync_point_cloud: bool = True,
        clean_unused_slots: bool = True,
        expected_fingerprint: Optional[str] = None,
        skip_string_attributes: bool = True,
        initial_cloud_hidden: bool = True,
        custom_material_binder: Optional[Callable[[Any, Any], Any]] = None,
        on_complete: Optional[Callable[[Dict[str, Any]], None]] = None,
        frame_budget_ms: float = DEFAULT_FRAME_BUDGET_MS,
        title: str = "Streaming World Regions",
    ) -> None:
        self.root = root
        self.root_name = getattr(root, "name", "MTK_World")
        self.stream_task = stream_task
        self.region_chunks = int(region_chunks)
        self.prefs = prefs
        self.atlas = atlas
        self.dynamic_entity_atlases = dynamic_entity_atlases
        self.collection = collection
        self.geometry_origin = geometry_origin
        self.container_type = container_type
        self.sync_point_cloud = sync_point_cloud
        self.clean_unused_slots = clean_unused_slots
        self.expected_fingerprint = expected_fingerprint
        self.skip_string_attributes = skip_string_attributes
        self.initial_cloud_hidden = initial_cloud_hidden
        self.custom_material_binder = custom_material_binder
        self.on_complete = on_complete
        self.frame_budget_ms = max(2.0, float(frame_budget_ms))
        self.title = title

        self.seen_coords: Set[Tuple[int, int]] = set()
        self.mesh_objects: List[Any] = []
        self.cloud_objects: List[Any] = []
        self.inject_ms: float = 0.0
        self.materials_ms: float = 0.0
        self.t_start: float = time.perf_counter()
        self.finished: bool = False
        self.cancelled: bool = False
        self._reporter: Optional[BlenderProgressReporter] = None

        clear_flat_unified_children(root, clear_meshes=True, clear_clouds=sync_point_cloud)

    def _ingest_item(self, item: Tuple[Tuple[int, int], Any, Any]) -> None:
        coord, mesh_data, cloud_data = item
        rx, rz = int(coord[0]), int(coord[1])
        self.seen_coords.add((rx, rz))

        if mesh_data is not None and getattr(mesh_data, "vertex_count", 0) > 0:
            region_obj = get_or_create_region_mesh(
                self.root,
                rx,
                rz,
                collection=self.collection,
                geometry_origin=self.geometry_origin,
                container_type=self.container_type,
            )
            t_in = time.perf_counter()
            inject_mesh_data(
                mesh_data,
                region_obj.data,
                update_topology=True,
                update_normals=False,
                skip_string_attributes=self.skip_string_attributes,
            )
            self.inject_ms += (time.perf_counter() - t_in) * 1000.0

            t_mat = time.perf_counter()
            if self.custom_material_binder is not None:
                self.custom_material_binder(region_obj, mesh_data)
            else:
                used_chunk_ids = mesh_data.used_materials()
                dyn_atlases = self.dynamic_entity_atlases
                if dyn_atlases is None:
                    dyn_atlases = resolve_dynamic_entity_atlases(mesh_data)
                materials_are_slots = getattr(mesh_data, "materials_are_slots", False)
                ensure_world_materials(
                    region_obj,
                    prefs=self.prefs,
                    atlas=self.atlas,
                    used_chunk_ids=used_chunk_ids,
                    dynamic_entity_atlases=dyn_atlases,
                    clean_unused_slots=self.clean_unused_slots,
                    material_indices_are_slots=materials_are_slots,
                    expected_fingerprint=self.expected_fingerprint,
                    face_materials_mv=mesh_data.face_materials_memoryview(),
                    material_indices_are_raw_chunk_ids=not materials_are_slots,
                )
            self.materials_ms += (time.perf_counter() - t_mat) * 1000.0
            self.mesh_objects.append(region_obj)

        if self.sync_point_cloud and cloud_data is not None and len(cloud_data) > 0:
            cloud_obj = get_or_create_region_cloud(
                self.root,
                rx,
                rz,
                collection=self.collection,
                geometry_origin=self.geometry_origin,
            )
            with suppress_cloud_dirty_tracking():
                inject_voxel_point_cloud(cloud_obj, cloud_data)
                setup_voxel_mask_modifier(
                    cloud_obj,
                    initial_hidden=self.initial_cloud_hidden,
                    force_update=True,
                )
                mark_cloud_clean(cloud_obj)
            self.cloud_objects.append(cloud_obj)

    def _finalize(self) -> Dict[str, Any]:
        self.finished = True
        _ACTIVE_STREAMERS.pop(self.root_name, None)

        if self._reporter is not None:
            try:
                self._reporter.close()
            except Exception:
                pass
            self._reporter = None

        # Prune stale regions not present in the completed stream
        if not self.cancelled:
            mg = find_group_empty(self.root, ROLE_MESH_GROUP)
            if mg is not None:
                for ch in list(getattr(mg, "children", [])):
                    c = get_region_coord(ch)
                    if c is not None and c not in self.seen_coords:
                        remove_object_and_data(ch)
            if self.sync_point_cloud:
                cg = find_group_empty(self.root, ROLE_CLOUD_GROUP)
                if cg is not None:
                    for ch in list(getattr(cg, "children", [])):
                        c = get_region_coord(ch)
                        if c is not None and c not in self.seen_coords:
                            remove_object_and_data(ch)

        all_meshes = iter_world_mesh_children(self.root)
        total_verts = sum(len(m.data.vertices) for m in all_meshes if getattr(m, "data", None))
        total_faces = sum(len(m.data.polygons) for m in all_meshes if getattr(m, "data", None))
        stats = {
            "root": self.root,
            "mesh_objects": self.mesh_objects,
            "cloud_objects": self.cloud_objects,
            "region_count": len(all_meshes),
            "vertex_count": total_verts,
            "face_count": total_faces,
            "inject_ms": self.inject_ms,
            "materials_ms": self.materials_ms,
            "total_ms": (time.perf_counter() - self.t_start) * 1000.0,
            "cancelled": self.cancelled,
        }
        if self.on_complete is not None:
            try:
                self.on_complete(stats)
            except Exception as exc:
                logger.warning("RegionStreamSession on_complete error: %s", exc)
        return stats

    def _timer_step(self) -> Optional[float]:
        if self.finished or self.cancelled:
            return None
        # Abort cleanly if root object was deleted by user during streaming
        try:
            _ = self.root.name
        except ReferenceError:
            self.cancel()
            return None

        budget_sec = self.frame_budget_ms / 1000.0
        t0 = time.perf_counter()
        ingested_any = False

        while (time.perf_counter() - t0) < budget_sec:
            item = self.stream_task.try_next()
            if item is None:
                break
            self._ingest_item(item)
            ingested_any = True

        total = max(1, int(self.stream_task.total_regions))
        done = int(self.stream_task.completed_regions)
        if self._reporter is not None:
            try:
                self._reporter.update(done, total, message=f"Regions {done}/{total}")
            except Exception:
                pass

        if self.stream_task.is_finished():
            # Drain any final items that arrived concurrently with worker_done
            while True:
                item = self.stream_task.try_next()
                if item is None:
                    break
                self._ingest_item(item)
            self._finalize()
            return None

        return 0.016 if ingested_any else 0.008

    def start(self) -> "RegionStreamSession":
        """Starts progressive non-blocking frame-budgeted streaming via `bpy.app.timers`."""
        prev = _ACTIVE_STREAMERS.get(self.root_name)
        if prev is not None and not prev.finished:
            prev.cancel()
        _ACTIVE_STREAMERS[self.root_name] = self

        total = max(1, int(self.stream_task.total_regions))
        try:
            self._reporter = BlenderProgressReporter(
                context=getattr(bpy, "context", None),
                total=total,
                title=self.title,
            )
        except Exception:
            self._reporter = None

        bpy.app.timers.register(self._timer_step, first_interval=0.0)
        return self

    def drain_sync(self, timeout_sec: float = 30.0) -> Dict[str, Any]:
        """Synchronously drains all streamed regions (for headless / `run_async=False` callers)."""
        deadline = time.monotonic() + timeout_sec
        while not self.stream_task.is_finished() and time.monotonic() < deadline:
            item = self.stream_task.try_next()
            if item is not None:
                self._ingest_item(item)
            else:
                time.sleep(0.001)
        while True:
            item = self.stream_task.try_next()
            if item is None:
                break
            self._ingest_item(item)
        return self._finalize()

    def cancel(self) -> None:
        """Cancels active streaming and stops the background Rust worker."""
        self.cancelled = True
        try:
            self.stream_task.cancel()
        except Exception:
            pass
        if not self.finished:
            self._finalize()


def start_region_stream(
    root: Any,
    voxel_world: Any,
    region_chunks: int,
    *,
    center_chunk: Optional[Tuple[int, int]] = None,
    sync_point_cloud: bool = True,
    buffer_capacity: int = 4,
    progressive: bool = True,
    **kwargs: Any,
) -> Dict[str, Any]:
    """
    Canonical SSOT entry point to stream regions from any `VoxelWorld` into `root`.

    - When `progressive=True` (interactive Blender UI): registers a 12ms frame-budgeted timer
      and returns immediately with `{"streaming": True, "session": session, ...}`.
    - When `progressive=False` (headless / tests / `run_async=False`): drains synchronously
      and returns the finalized stats dict.
    """
    stream_task = voxel_world.start_region_stream(
        int(region_chunks),
        center_chunk=center_chunk,
        include_point_cloud=sync_point_cloud,
        buffer_capacity=buffer_capacity,
    )
    session = RegionStreamSession(
        root,
        stream_task,
        region_chunks,
        sync_point_cloud=sync_point_cloud,
        **kwargs,
    )
    if progressive and hasattr(bpy, "app") and hasattr(bpy.app, "timers") and not getattr(bpy.app, "background", False):
        session.start()
        return {
            "root": root,
            "streaming": True,
            "session": session,
            "region_count": int(stream_task.total_regions),
            "mesh_objects": [],
            "cloud_objects": [],
            "vertex_count": 0,
            "face_count": 0,
            "inject_ms": 0.0,
            "materials_ms": 0.0,
        }
    stats = session.drain_sync()
    stats["streaming"] = False
    stats["session"] = session
    return stats


def cancel_active_region_streams() -> None:
    """Cancels all active progressive region streams."""
    for session in list(_ACTIVE_STREAMERS.values()):
        session.cancel()
    _ACTIVE_STREAMERS.clear()


__all__ = [
    "DEFAULT_FRAME_BUDGET_MS",
    "RegionStreamSession",
    "start_region_stream",
    "cancel_active_region_streams",
]
