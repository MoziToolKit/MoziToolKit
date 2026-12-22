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

from ...bridge.world import resolve_dynamic_entity_slots
from ..progress import BlenderProgressReporter
from .assembler import persist_dynamic_entity_slots
from .regions import (
    PROP_REGION_HASH,
    clear_flat_unified_children,
    ingest_single_region,
    iter_world_cloud_children,
    iter_world_mesh_children,
    prune_stale_regions,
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
        dynamic_entity_slots: Optional[Dict[str, Tuple[int, int]]] = None,
        custom_material_binder: Optional[Callable[[Any, Any], Any]] = None,
        on_complete: Optional[Callable[[Dict[str, Any]], None]] = None,
        frame_budget_ms: float = DEFAULT_FRAME_BUDGET_MS,
        title: str = "Streaming World Regions",
    ) -> None:
        self.root = root
        self.root_name = getattr(root, "name", "MTK_World")
        cid = root.get("mtk:container_id") if hasattr(root, "get") else None
        self.stream_key = str(cid) if cid else self.root_name
        self.stream_task = stream_task
        self.region_chunks = int(region_chunks)
        self.prefs = prefs
        self.atlas = atlas
        self.dynamic_entity_atlases = dynamic_entity_atlases
        self.dynamic_entity_slots: Dict[str, Tuple[int, int]] = (
            {str(k): (int(v[0]), int(v[1])) for k, v in dynamic_entity_slots.items()}
            if dynamic_entity_slots
            else {}
        )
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

        raw_skipped = getattr(stream_task, "skipped_regions", None) or ()
        self.skipped_regions: Set[Tuple[int, int]] = {
            (int(c[0]), int(c[1])) for c in raw_skipped
        }
        raw_hashes = getattr(stream_task, "region_hashes", None) or {}
        self.region_hashes: Dict[Tuple[int, int], str] = {
            (int(k[0]), int(k[1])): str(v) for k, v in raw_hashes.items() if v
        }
        self.seen_coords: Set[Tuple[int, int]] = set(self.skipped_regions)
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

        step = ingest_single_region(
            self.root,
            rx,
            rz,
            mesh_data=mesh_data,
            cloud_data=cloud_data,
            sync_mesh=True,
            sync_point_cloud=self.sync_point_cloud,
            prefs=self.prefs,
            atlas=self.atlas,
            dynamic_entity_atlases=self.dynamic_entity_atlases,
            collection=self.collection,
            geometry_origin=self.geometry_origin,
            container_type=self.container_type,
            clean_unused_slots=self.clean_unused_slots,
            expected_fingerprint=self.expected_fingerprint,
            skip_string_attributes=self.skip_string_attributes,
            initial_cloud_hidden=self.initial_cloud_hidden,
            custom_material_binder=self.custom_material_binder,
        )
        self.inject_ms += step["inject_ms"]
        self.materials_ms += step["materials_ms"]
        region_hash = self.region_hashes.get((rx, rz))
        if step["mesh_obj"] is not None:
            if region_hash:
                try:
                    step["mesh_obj"][PROP_REGION_HASH] = region_hash
                except Exception:
                    pass
            self.mesh_objects.append(step["mesh_obj"])
        if step["cloud_obj"] is not None:
            if region_hash:
                try:
                    step["cloud_obj"][PROP_REGION_HASH] = region_hash
                except Exception:
                    pass
            self.cloud_objects.append(step["cloud_obj"])

        item_slots = resolve_dynamic_entity_slots(mesh_data)
        if item_slots:
            prev_len = len(self.dynamic_entity_slots)
            self.dynamic_entity_slots.update(item_slots)
            targets = [step["mesh_obj"], step["cloud_obj"]]
            if len(self.dynamic_entity_slots) != prev_len or self.root is not None:
                targets.insert(0, self.root)
            persist_dynamic_entity_slots(targets, self.dynamic_entity_slots)
        elif self.dynamic_entity_slots:
            persist_dynamic_entity_slots(
                [step["mesh_obj"], step["cloud_obj"]],
                self.dynamic_entity_slots,
            )

    def _finalize(self) -> Dict[str, Any]:
        self.finished = True
        if _ACTIVE_STREAMERS.get(self.stream_key) is self:
            _ACTIVE_STREAMERS.pop(self.stream_key, None)

        if self._reporter is not None:
            try:
                self._reporter.close()
            except Exception:
                pass
            self._reporter = None

        stream_error = getattr(self.stream_task, "error", None)
        if stream_error:
            logger.error("RegionStreamTask failed for '%s': %s", self.root_name, stream_error)

        # Prune stale regions not present in the completed stream (skip mesh prune if worker errored)
        if not self.cancelled and not stream_error:
            prune_stale_regions(
                self.root,
                self.seen_coords,
                prune_meshes=True,
                prune_clouds=self.sync_point_cloud,
            )

        if self.dynamic_entity_slots:
            persist_dynamic_entity_slots(
                [self.root] + self.mesh_objects + self.cloud_objects,
                self.dynamic_entity_slots,
            )

        all_meshes = iter_world_mesh_children(self.root)
        all_clouds = iter_world_cloud_children(self.root)
        total_verts = sum(len(m.data.vertices) for m in all_meshes if getattr(m, "data", None))
        total_faces = sum(len(m.data.polygons) for m in all_meshes if getattr(m, "data", None))
        stats = {
            "root": self.root,
            "mesh_objects": all_meshes,
            "cloud_objects": all_clouds,
            "updated_mesh_objects": self.mesh_objects,
            "updated_region_count": len(self.mesh_objects),
            "skipped_region_count": len(self.skipped_regions),
            "region_count": len(all_meshes),
            "vertex_count": total_verts,
            "face_count": total_faces,
            "inject_ms": self.inject_ms,
            "materials_ms": self.materials_ms,
            "total_ms": (time.perf_counter() - self.t_start) * 1000.0,
            "cancelled": self.cancelled,
            "error": stream_error,
            "dynamic_entity_slots": dict(self.dynamic_entity_slots) if self.dynamic_entity_slots else None,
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
        prev = _ACTIVE_STREAMERS.get(self.stream_key)
        if prev is not None and not prev.finished:
            prev.cancel()
        _ACTIVE_STREAMERS[self.stream_key] = self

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

    def drain_sync(self, timeout_sec: float = 300.0) -> Dict[str, Any]:
        """Synchronously drains all streamed regions (for headless / `run_async=False` callers)."""
        if hasattr(self.stream_task, "drain_all"):
            items, timed_out = self.stream_task.drain_all(int(timeout_sec * 1000))
            for item in items:
                self._ingest_item(item)
            if timed_out:
                self.cancelled = True
                logger.warning(
                    "RegionStreamSession.drain_sync timed out after %.1fs for '%s' (%d/%d regions)",
                    timeout_sec,
                    self.root_name,
                    int(self.stream_task.completed_regions),
                    int(self.stream_task.total_regions),
                )
            return self._finalize()

        deadline = time.monotonic() + timeout_sec
        timed_out = False
        while not self.stream_task.is_finished():
            if time.monotonic() >= deadline:
                timed_out = True
                logger.warning(
                    "RegionStreamSession.drain_sync timed out after %.1fs for '%s' (%d/%d regions)",
                    timeout_sec,
                    self.root_name,
                    int(self.stream_task.completed_regions),
                    int(self.stream_task.total_regions),
                )
                break
            item = self.stream_task.try_next()
            if item is not None:
                self._ingest_item(item)
            else:
                time.sleep(0.001)
        if timed_out:
            self.cancelled = True
            try:
                self.stream_task.cancel()
            except Exception:
                pass
        else:
            while True:
                item = self.stream_task.try_next()
                if item is None:
                    break
                self._ingest_item(item)
        stats = self._finalize()
        if stats.get("error"):
            raise RuntimeError(str(stats["error"]))
        return stats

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
    stream_task: Optional[Any] = None,
    center_chunk: Optional[Tuple[int, int]] = None,
    sync_point_cloud: bool = True,
    buffer_capacity: int = 4,
    progressive: bool = True,
    **kwargs: Any,
) -> Dict[str, Any]:
    """
    Canonical SSOT entry point to stream regions from any `VoxelWorld` or pre-created
    `RegionStreamTask` into `root`.

    - When `progressive=True` (interactive Blender UI): registers a 12ms frame-budgeted timer
      and returns immediately with `{"streaming": True, "session": session, ...}`.
    - When `progressive=False` (headless / tests / `run_async=False`): drains synchronously
      and returns the finalized stats dict.
    """
    if stream_task is None:
        stream_task = voxel_world.start_region_stream(
            int(region_chunks),
            center_chunk=center_chunk,
            include_point_cloud=sync_point_cloud,
            buffer_capacity=buffer_capacity,
        )
    if "dynamic_entity_slots" not in kwargs and voxel_world is not None:
        world_slots = resolve_dynamic_entity_slots(None, voxel_world)
        if world_slots:
            kwargs["dynamic_entity_slots"] = world_slots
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
