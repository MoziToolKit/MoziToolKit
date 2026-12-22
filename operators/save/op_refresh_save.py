"""
MoziToolKit Operator: Refresh Minecraft Save Model.

Seamlessly reloads voxel chunk geometry from local MCA/NBT files using stored
AABB selection coordinates, updating mesh and companion point cloud in-place.
Uses single-pass rolling-context region streaming (`region_chunks >= 1`) or
unified monolithic meshing (`region_chunks == 0`) with zero double-meshing.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

import bpy
from bpy.props import BoolProperty

from ...bridge.diagnostics import format_timing_parts
from ...bridge.meshing_options import parse_region_chunks
from ...bridge.save import load_and_mesh_minecraft_save, start_save_region_stream
from ...bridge.world import prepare_world_mesh_context
from ...utils.assets import (
    begin_cache_task,
    can_execute_asset_pipeline,
    check_asset_cache_status,
    end_cache_task,
    ensure_pipeline_assets_ready_sync,
    is_cache_read_blocked,
    prepare_asset_context,
    run_task_with_asset_guard,
)
from ...utils.async_task import AsyncTask, ModalTaskRunner
from ...utils.materials.builder.atlas_refresh import reload_atlas_images
from ...utils.progress import BlenderProgressReporter, blender_progress_scope
from ...utils.save import apply_imported_save_to_blender, apply_streamed_save_to_blender
from ...utils.system.dependencies import get_prefs
from ...utils.system.save_registry import get_save_registry

from .properties import (
    get_save_properties,
    sync_save_properties_to_custom_props,
)
from .utils import (
    ensure_unique_save_uuid,
    pop_pending_selector_apply,
    resolve_save_container,
)

logger = logging.getLogger("MoziToolKit.Operators.Save.Refresh")


def _make_one_shot_callback(cb: Optional[Any]):
    """Wraps an optional `(ok: bool, message: str)` callback so it fires at most once."""
    fired = False

    def _fire(ok: bool, message: str) -> None:
        nonlocal fired
        if fired or cb is None:
            return
        fired = True
        try:
            cb(ok, message)
        except Exception as exc:
            logger.debug("Selector completion callback error: %s", exc)

    return _fire


class MOZI_OT_refresh_save_mesh(bpy.types.Operator):
    """Seamlessly re-reads Minecraft save files and updates the existing mesh in-place"""

    bl_idname = "mozi.refresh_save_mesh"
    bl_label = "Refresh Save Model"
    bl_description = "Reload Minecraft chunk geometry and refresh this container's mesh in-place"
    bl_options = {"REGISTER"}

    run_async: BoolProperty(
        name="Run Asynchronously",
        description="Run calculation in non-blocking background thread with live status bar progress",
        default=True,
        options={"HIDDEN"},
    )  # type: ignore

    _runner: Optional[ModalTaskRunner] = None

    @classmethod
    def poll(cls, context):
        if not context:
            return False
        active = getattr(context, "active_object", None)
        root, mesh, _ = resolve_save_container(active)
        target = root or mesh
        if not target or not hasattr(target, "get"):
            return False
        if not bool(target.get("mozi_save_uuid") or target.get("mtk:container_id")):
            return False

        prefs = get_prefs(context)
        can_run, reason = can_execute_asset_pipeline(prefs)
        if not can_run:
            if hasattr(cls, "poll_message_set"):
                cls.poll_message_set(reason)
            return False
        blocked, lock_reason = is_cache_read_blocked(prefs)
        if blocked:
            if hasattr(cls, "poll_message_set"):
                cls.poll_message_set(lock_reason)
            return False
        return True

    def execute(self, context):
        active = getattr(context, "active_object", None)
        root, mesh, _cloud = resolve_save_container(active)
        target = root or mesh
        if not target or not hasattr(target, "get"):
            self.report({"WARNING"}, "No valid Minecraft Save container or mesh selected.")
            return {"CANCELLED"}

        save_uuid = ensure_unique_save_uuid(target)
        pending = pop_pending_selector_apply(save_uuid) if save_uuid else None
        notify_done = _make_one_shot_callback(pending.on_done if pending is not None else None)

        def _fail(level: str, msg: str):
            self.report({level}, msg)
            notify_done(False, msg)
            return {"CANCELLED"}

        prefs = get_prefs(context)
        try:
            from ...utils.system.network import sync_system_proxies
            sync_system_proxies()
        except Exception:
            pass

        # Asset readiness gate: verify valid vanilla client base pack before proceeding
        can_run, reason = can_execute_asset_pipeline(prefs)
        if not can_run:
            return _fail("WARNING", reason)
        blocked, lock_reason = is_cache_read_blocked(prefs)
        if blocked:
            return _fail("WARNING", lock_reason)

        registry = get_save_registry()
        world_dir = registry.get_world_dir(save_uuid)

        if not world_dir or not world_dir.exists():
            msg = (
                f"Local save path for '{target.get('mtk_world_name', 'Save')}' not found. "
                "Please click 'Relink Save Folder' to associate your local world folder."
            )
            self.report({"WARNING"}, msg)
            notify_done(False, "Local save folder not found")
            if pending is None and hasattr(bpy.ops.mozi, "relink_save_folder"):
                try:
                    return bpy.ops.mozi.relink_save_folder("INVOKE_DEFAULT", target_uuid=save_uuid)
                except Exception:
                    pass
            return {"CANCELLED"}

        props = get_save_properties(target)
        from ...bridge.config_validation import (
            sanitize_dimension,
            sanitize_int_vec3_property,
        )
        from ...bridge.meshing_options import resolve_meshing_options

        if pending is not None:
            dimension = sanitize_dimension(pending.dimension, name="dimension", log=logger)
            min_block = sanitize_int_vec3_property("min_coord", pending.min_coord, (-64, -64, -64), log=logger)
            max_block = sanitize_int_vec3_property("max_coord", pending.max_coord, (64, 320, 64), log=logger)
            mesh_opts = resolve_meshing_options(explicit=pending.meshing_opts, prefs=prefs, log=logger)
        else:
            if props:
                dimension = sanitize_dimension(props.dimension, name="dimension", log=logger)
                min_block = sanitize_int_vec3_property("min_coord", props.min_coord, (-64, -64, -64), log=logger)
                max_block = sanitize_int_vec3_property("max_coord", props.max_coord, (64, 320, 64), log=logger)
            else:
                dimension = sanitize_dimension(
                    target.get("mtk_dimension", "overworld"), name="mtk_dimension", log=logger
                )
                min_block = sanitize_int_vec3_property(
                    "mtk_min_coord", target.get("mtk_min_coord", (-64, -64, -64)), (-64, -64, -64), log=logger
                )
                max_block = sanitize_int_vec3_property(
                    "mtk_max_coord", target.get("mtk_max_coord", (64, 320, 64)), (64, 320, 64), log=logger
                )

            meshing_props = getattr(target, "mozi_meshing", None)
            if meshing_props is not None and not getattr(meshing_props, "is_initialized", False):
                meshing_props = None
            mesh_opts = resolve_meshing_options(props=meshing_props, obj=target, prefs=prefs, log=logger)

        from ...bridge.meshing_options import read_container_anchor, resolve_origin_anchor_for_bounds

        enable_ao = mesh_opts["enable_ao"]
        mesh_fluids = mesh_opts["mesh_fluids"]
        weld_mode = mesh_opts["weld_mode"]
        existing_anchor = read_container_anchor(target)
        # Keep the locked container anchor on Refresh so expanding/shrinking bounds never drifts.
        # Only override when 3D Selector explicitly changed origin_mode/origin_anchor.
        if pending is not None:
            sel_mode = mesh_opts.get("origin_mode", "bottom_center")
            sel_anchor = mesh_opts.get("origin_anchor", (0.0, 0.0, 0.0))
            if sel_mode == "manual":
                origin_anchor = resolve_origin_anchor_for_bounds("manual", sel_anchor, bounds=(min_block, max_block))
            elif sel_mode == "world_origin":
                origin_anchor = (0.0, 0.0, 0.0)
            else:
                origin_anchor = resolve_origin_anchor_for_bounds(
                    "bottom_center", sel_anchor, bounds=(min_block, max_block), existing_anchor=existing_anchor
                )
        else:
            origin_anchor = resolve_origin_anchor_for_bounds(
                mesh_opts.get("origin_mode", "bottom_center"),
                mesh_opts.get("origin_anchor", (0.0, 0.0, 0.0)),
                bounds=(min_block, max_block),
                existing_anchor=existing_anchor,
            )
        enable_ctm = mesh_opts["enable_ctm"]
        enable_animated_textures = mesh_opts["enable_animated_textures"]
        smooth_biome_blend = mesh_opts["smooth_biome_blend"]
        enable_greedy_meshing = mesh_opts["enable_greedy_meshing"]
        region_chunks = mesh_opts["region_chunks"]
        rc = parse_region_chunks(region_chunks, default=0)
        unknown_strat = getattr(prefs, "unknown_block_strategy", "FALLBACK_CUBE") if prefs else "FALLBACK_CUBE"
        level_name = str(target.get("mtk_world_name", "Minecraft World"))

        # Asset readiness gate. All bpy-touching work stays on this main thread;
        # the worker below only receives resolved assets and plain values.
        status = check_asset_cache_status(prefs)
        if status in ("NO_PACKS", "NO_VANILLA"):
            return _fail("WARNING", reason)
        if status in ("MISSING", "STALE"):
            try:
                self.report({"INFO"}, f"Asset cache is {status.lower()}; automatically precompiling before refreshing...")
                success, _ = ensure_pipeline_assets_ready_sync(prefs)
            except Exception as e:
                return _fail("ERROR", f"Failed to precompile assets: {e}")
            if not success:
                return _fail("ERROR", "Failed to precompile assets.")
            status = "READY"

        asset_context = prepare_asset_context(prefs)
        mesh_context = prepare_world_mesh_context(prefs, enable_animated_textures=enable_animated_textures)

        def _commit_live_props(live_root: Any) -> None:
            live_props = get_save_properties(live_root, ensure_synced=False) if live_root is not None else props
            if live_props is not None:
                live_props.suppress_dirty = True
                try:
                    live_props.dimension = dimension
                    live_props.min_coord = min_block
                    live_props.max_coord = max_block
                finally:
                    live_props.suppress_dirty = False
                    live_props.is_dirty = False
                    live_props.is_initialized = True
                sync_save_properties_to_custom_props(live_props, live_root, None)

        def _report_refresh_done(stats: Dict[str, Any]) -> str:
            skipped_cnt = int(stats.get("skipped_region_count", 0))
            skip_suffix = f" ({skipped_cnt} unchanged region(s) skipped)" if skipped_cnt > 0 else ""
            msg = (
                f"Refreshed '{stats['level_name']}': "
                f"{stats['polygon_count']:,} faces, {stats['voxel_count']:,} voxels"
                f"{skip_suffix} "
                f"in {format_timing_parts(stats.get('elapsed_ms', 0.0), stats.get('host_ms', 0.0))}"
            )
            self.report({"INFO"}, msg)
            return msg

        from ...utils.world.regions import (
            collect_existing_region_hashes,
            read_existing_unified_hash,
        )

        existing_region_hashes = (
            collect_existing_region_hashes(root, require_clouds=True)
            if (rc >= 1 and root is not None)
            else None
        )
        expected_content_hash = (
            read_existing_unified_hash(root, require_cloud=True)
            if (rc == 0 and root is not None)
            else None
        )

        # Synchronous mode (headless / tests)
        if not self.run_async:
            task_token = None
            task_guard = None
            try:
                task_token, task_guard = begin_cache_task(
                    prefs,
                    exclusive=False,
                    reason=f"Refreshing {level_name}",
                    cache_dir=asset_context.get("cache_dir"),
                )
                with blender_progress_scope(context, total=100, title=f"Refreshing {level_name}") as reporter:
                    if rc >= 1:
                        stream_task, meta, elapsed_ms = start_save_region_stream(
                            world_dir=world_dir,
                            dimension=dimension,
                            min_block=min_block,
                            max_block=max_block,
                            region_chunks=rc,
                            include_point_cloud=True,
                            prefs=prefs,
                            enable_ao=enable_ao,
                            mesh_fluids=mesh_fluids,
                            weld_mode=weld_mode,
                            origin_anchor=origin_anchor,
                            enable_ctm=enable_ctm,
                            enable_animated_textures=enable_animated_textures,
                            smooth_biome_blend=smooth_biome_blend,
                            enable_greedy_meshing=enable_greedy_meshing,
                            skin_cache_dir=mesh_context.get("skin_cache_dir"),
                            unknown_block_strategy=unknown_strat,
                            existing_region_hashes=existing_region_hashes,
                        )
                        live_root, stats = apply_streamed_save_to_blender(
                            stream_task=stream_task,
                            meta=meta,
                            elapsed_ms=elapsed_ms,
                            world_dir=world_dir,
                            dimension=dimension,
                            min_block=min_block,
                            max_block=max_block,
                            context=context,
                            prefs=prefs,
                            origin_anchor=origin_anchor,
                            reuse_existing=True,
                            enable_ao=enable_ao,
                            mesh_fluids=mesh_fluids,
                            weld_mode=weld_mode,
                            enable_ctm=enable_ctm,
                            enable_animated_textures=enable_animated_textures,
                            smooth_biome_blend=smooth_biome_blend,
                            enable_greedy_meshing=enable_greedy_meshing,
                            atlas=mesh_context.get("atlas"),
                            colormaps=mesh_context.get("colormaps"),
                            models=mesh_context.get("model_db"),
                            target_root=root,
                            region_chunks=rc,
                            stream_regions=False,
                        )
                    else:
                        load_kwargs: Dict[str, Any] = {
                            "world_dir": world_dir,
                            "dimension": dimension,
                            "min_block": min_block,
                            "max_block": max_block,
                            "prefs": prefs,
                            "enable_ao": enable_ao,
                            "mesh_fluids": mesh_fluids,
                            "weld_mode": weld_mode,
                            "origin_anchor": origin_anchor,
                            "enable_ctm": enable_ctm,
                            "enable_animated_textures": enable_animated_textures,
                            "smooth_biome_blend": smooth_biome_blend,
                            "enable_greedy_meshing": enable_greedy_meshing,
                            "skin_cache_dir": mesh_context.get("skin_cache_dir"),
                            "unknown_block_strategy": unknown_strat,
                            "progress_callback": reporter.on_progress,
                        }
                        if expected_content_hash:
                            load_kwargs["expected_content_hash"] = expected_content_hash
                        mesh_data, meta, storage, elapsed_ms = load_and_mesh_minecraft_save(**load_kwargs)
                        if meta.get("skipped") or mesh_data is None:
                            _commit_live_props(root)
                            msg = (
                                f"'{meta.get('level_name', level_name)}' is already up to date "
                                f"(hash verified in {elapsed_ms:.1f} ms; skipped rebuild)"
                            )
                            self.report({"INFO"}, msg)
                            notify_done(True, msg)
                            return {"FINISHED"}
                        live_root, stats = apply_imported_save_to_blender(
                            mesh_data=mesh_data,
                            meta=meta,
                            storage=storage,
                            elapsed_ms=elapsed_ms,
                            world_dir=world_dir,
                            dimension=dimension,
                            min_block=min_block,
                            max_block=max_block,
                            context=context,
                            prefs=prefs,
                            origin_anchor=origin_anchor,
                            reuse_existing=True,
                            enable_ao=enable_ao,
                            mesh_fluids=mesh_fluids,
                            weld_mode=weld_mode,
                            enable_ctm=enable_ctm,
                            enable_animated_textures=enable_animated_textures,
                            smooth_biome_blend=smooth_biome_blend,
                            enable_greedy_meshing=enable_greedy_meshing,
                            atlas=mesh_context.get("atlas"),
                            colormaps=mesh_context.get("colormaps"),
                            models=mesh_context.get("model_db"),
                            target_root=root,
                            region_chunks=rc,
                        )

                _commit_live_props(live_root or root)
                summary = _report_refresh_done(stats)
                notify_done(True, summary)
                return {"FINISHED"}
            except Exception as e:
                logger.exception("Failed refreshing save model")
                return _fail("ERROR", f"Save refresh failed: {e}")
            finally:
                end_cache_task(task_token, task_guard)

        # Asynchronous non-blocking modal execution with asset guard
        try:
            task_token, task_guard = begin_cache_task(
                prefs,
                exclusive=False,
                reason=f"Refreshing {level_name}",
                cache_dir=asset_context.get("cache_dir"),
            )
        except Exception as e:
            return _fail("WARNING", str(e))

        target_kwargs: Dict[str, Any] = {
            "world_dir": world_dir,
            "dimension": dimension,
            "min_block": min_block,
            "max_block": max_block,
            "prefs": prefs,
            "enable_ao": enable_ao,
            "mesh_fluids": mesh_fluids,
            "weld_mode": weld_mode,
            "origin_anchor": origin_anchor,
            "enable_ctm": enable_ctm,
            "enable_animated_textures": enable_animated_textures,
            "smooth_biome_blend": smooth_biome_blend,
            "enable_greedy_meshing": enable_greedy_meshing,
            "model_db": mesh_context["model_db"],
            "atlas": mesh_context["atlas"],
            "biome_resolver": mesh_context["biome_resolver"],
            "colormaps": mesh_context.get("colormaps"),
            "ctm_solver": mesh_context["ctm_solver"] if enable_ctm else None,
            "num_threads": mesh_context["num_threads"],
            "skin_cache_dir": mesh_context.get("skin_cache_dir"),
            "cache_package_path": mesh_context.get("cache_package_path"),
            "resolve_prefs": False,
            "resolve_ctm": False,
            "unknown_block_strategy": unknown_strat,
        }
        if rc >= 1:
            target_func = start_save_region_stream
            target_kwargs["region_chunks"] = rc
            target_kwargs["include_point_cloud"] = True
            if existing_region_hashes:
                target_kwargs["existing_region_hashes"] = existing_region_hashes
        else:
            target_func = load_and_mesh_minecraft_save
            if expected_content_hash:
                target_kwargs["expected_content_hash"] = expected_content_hash

        task = AsyncTask(
            target=run_task_with_asset_guard,
            kwargs={
                "target_func": target_func,
                "target_kwargs": target_kwargs,
                "prefs": prefs,
                "task_title": f"Refreshing {level_name}",
                "asset_context": asset_context,
            },
        )

        handed_off_to_stream = False

        def on_success(result_tuple):
            nonlocal handed_off_to_stream
            result, did_precompile = result_tuple
            if did_precompile:
                try:
                    reload_atlas_images(prefs)
                except Exception:
                    pass

            if rc >= 1:
                stream_task, meta, elapsed_ms = result

                def _on_stream_done(stream_stats: Dict[str, Any]) -> None:
                    err = stream_stats.get("error")
                    if err:
                        logger.error("Save refresh stream error for '%s': %s", level_name, err)
                        notify_done(False, f"Refresh stream error: {err}")
                    else:
                        resolved_root = stream_stats.get("root") or root
                        _commit_live_props(resolved_root)
                        skipped_cnt = int(stream_stats.get("skipped_region_count", 0))
                        skip_suffix = f" ({skipped_cnt} unchanged skipped)" if skipped_cnt > 0 else ""
                        msg = (
                            f"Refreshed '{meta.get('level_name', level_name)}': "
                            f"{int(stream_stats.get('face_count', 0)):,} faces "
                            f"across {int(stream_stats.get('region_count', 0))} regions{skip_suffix}"
                        )
                        logger.info(msg)
                        notify_done(True, msg)

                live_root, stats = apply_streamed_save_to_blender(
                    stream_task=stream_task,
                    meta=meta,
                    elapsed_ms=elapsed_ms,
                    world_dir=world_dir,
                    dimension=dimension,
                    min_block=min_block,
                    max_block=max_block,
                    context=context,
                    prefs=prefs,
                    origin_anchor=origin_anchor,
                    reuse_existing=True,
                    enable_ao=enable_ao,
                    mesh_fluids=mesh_fluids,
                    weld_mode=weld_mode,
                    enable_ctm=enable_ctm,
                    enable_animated_textures=enable_animated_textures,
                    smooth_biome_blend=smooth_biome_blend,
                    enable_greedy_meshing=enable_greedy_meshing,
                    atlas=mesh_context.get("atlas"),
                    colormaps=mesh_context.get("colormaps"),
                    models=mesh_context.get("model_db"),
                    target_root=root,
                    region_chunks=rc,
                    stream_regions=True,
                    on_complete=_on_stream_done,
                )
                if stats.get("streaming"):
                    handed_off_to_stream = True
                    self.report(
                        {"INFO"},
                        f"Streaming refresh for '{stats['level_name']}' across {stats['region_count']} regions...",
                    )
                else:
                    _commit_live_props(live_root or root)
                    summary = _report_refresh_done(stats)
                    notify_done(True, summary)
                return

            mesh_data, meta, storage, elapsed_ms = result
            if meta.get("skipped") or mesh_data is None:
                _commit_live_props(root)
                msg = (
                    f"'{meta.get('level_name', level_name)}' is already up to date "
                    f"(hash verified in {elapsed_ms:.1f} ms; skipped rebuild)"
                )
                self.report({"INFO"}, msg)
                notify_done(True, msg)
                return
            live_root, stats = apply_imported_save_to_blender(
                mesh_data=mesh_data,
                meta=meta,
                storage=storage,
                elapsed_ms=elapsed_ms,
                world_dir=world_dir,
                dimension=dimension,
                min_block=min_block,
                max_block=max_block,
                context=context,
                prefs=prefs,
                origin_anchor=origin_anchor,
                reuse_existing=True,
                enable_ao=enable_ao,
                mesh_fluids=mesh_fluids,
                weld_mode=weld_mode,
                enable_ctm=enable_ctm,
                enable_animated_textures=enable_animated_textures,
                smooth_biome_blend=smooth_biome_blend,
                enable_greedy_meshing=enable_greedy_meshing,
                atlas=mesh_context.get("atlas"),
                colormaps=mesh_context.get("colormaps"),
                models=mesh_context.get("model_db"),
                target_root=root,
                region_chunks=rc,
            )
            _commit_live_props(live_root or root)
            summary = _report_refresh_done(stats)
            notify_done(True, summary)

        def on_error(err):
            msg = f"Save refresh failed: {err}"
            self.report({"ERROR"}, msg)
            notify_done(False, msg)

        def on_cleanup():
            end_cache_task(task_token, task_guard)
            if not handed_off_to_stream:
                notify_done(False, "Refresh cancelled")

        reporter = BlenderProgressReporter(context=context, total=100, title=f"Refreshing {level_name}")
        try:
            self._runner = ModalTaskRunner(
                operator=self,
                context=context,
                task=task,
                reporter=reporter,
                on_success=on_success,
                title=f"Refreshing {level_name}",
            )
            self._runner.on_error = on_error
            self._runner.on_cleanup = on_cleanup
            return self._runner.start()
        except Exception as exc:
            end_cache_task(task_token, task_guard)
            notify_done(False, f"Refresh failed: {exc}")
            raise

    def modal(self, context, event):
        if self._runner is not None:
            return self._runner.modal(event)
        return {"FINISHED"}


OPERATOR_CLASSES = (
    MOZI_OT_refresh_save_mesh,
)
