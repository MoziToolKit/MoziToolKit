"""
Unified Voxel Mesh Reconstruction Operator.
Reconstructs voxel surface mesh with manifold topology, smooth AO, fluids, and atlas shaders.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional, Tuple
import bpy

from ...utils.system import get_prefs, register_menu_item
from ...utils.async_task import AsyncTask, ModalTaskRunner
from ...utils.progress import BlenderProgressReporter
from ...bridge.diagnostics import format_timing
from ...bridge.point_cloud import extract_voxel_point_cloud
from ...bridge.world import (
    clear_world_sessions,
    get_world_pipeline_assets,
    mesh_voxel_storage,
    prepare_world_mesh_context,
    scan_unknown_blocks,
    get_world_session_dynamic_entity_atlases,
)
from ...utils.materials.builder.world_binding import ensure_world_materials
from ...bridge.mesh import inject_mesh_data
from ...bridge.sync import get_sync_bridge_session
from ...bridge.assets import check_cache_dirty, invalidate_asset_cache_memory
from ...utils.materials.builder.atlas_refresh import reload_atlas_images
from ...utils.assets import (
    can_execute_asset_pipeline,
    prepare_asset_context,
    check_asset_cache_status,
    ensure_pipeline_assets_ready_sync,
    run_task_with_asset_guard,
    snapshot_pack_config,
)
from ...utils.mesh.ownership import (
    ORIGIN_EXTERNAL,
    ORIGIN_VOXEL,
    classify_origin,
    stamp_geometry_origin,
)
from ...bridge.meshing_options import (
    parse_region_chunks,
    sync_meshing_options_to_target,
    write_meshing_options_to_object,
)
from ...utils.world.regions import (
    ROLE_CLOUD_GROUP,
    ROLE_MESH_GROUP,
    clear_region_groups,
    extract_merged_storage_from_root,
    find_group_empty,
    iter_world_cloud_children,
    sync_regions_to_blender,
    try_incremental_region_cloud_rebuild,
)
from ..common import CommonMeshingOptionsMixin
from .rebuild_targets import (
    _safe_set_custom_prop,
    _resolve_mesh_rebuild_targets_from_root,
    resolve_mesh_rebuild_targets,
    _live_session_matches_container,
    get_or_create_container_mesh,
)
from .rebuild_context import (
    resolve_rebuild_flags,
    prepare_rebuild_asset_context,
    draw_unknown_blocks_dialog,
    check_unknown_blocks,
    unpack_cloud_rebuild_result,
    apply_rebuilt_mesh_biomes,
)

logger = logging.getLogger("MoziToolKit.Operators.Mesh.Rebuild")


def _execute_live_rebuild(operator, context, prefs, status, session, root_container, world_mesh_obj):
    from ...utils.world.sync_container import get_or_create_world_mesh_object, update_world_mesh

    run_async = bool(getattr(operator, "run_async", True))
    needs_precompile = status in ("MISSING", "STALE")
    flags = resolve_rebuild_flags(operator, root_container, world_mesh_obj, prefs)
    asset_context = (
        prepare_asset_context(prefs)
        if needs_precompile
        else {"status": status, "stack": None, "cache_dir": None, "num_threads": None}
    )
    prefs_snapshot = snapshot_pack_config(prefs) if run_async else prefs

    def _reload_session_if_needed(target_prefs, force_reload: bool) -> bool:
        if not hasattr(session, "check_and_reload_dirty_cache"):
            return False
        try:
            return bool(session.check_and_reload_dirty_cache(prefs=target_prefs, force=force_reload))
        except Exception as exc:
            logger.warning("Failed dirty cache check during live rebuild: %s", exc)
            return False

    region_chunks = parse_region_chunks(flags.get("region_chunks", "4"), default=0)

    def do_live_rebuild(progress_callback=None):
        need_force = needs_precompile or (getattr(session, "atlas", None) is None)
        did_reload = _reload_session_if_needed(prefs_snapshot, force_reload=need_force)
        if hasattr(session, "set_region_chunks"):
            session.set_region_chunks(region_chunks)
        if hasattr(session, "update_meshing_config"):
            try:
                if session.update_meshing_config(flags, prefs=prefs_snapshot):
                    did_reload = True
            except Exception as exc:
                logger.warning("Failed updating Live Sync meshing config during rebuild: %s", exc)
        if region_chunks >= 1 and hasattr(session, "rebuild_sections_only"):
            session.rebuild_sections_only()
            return session, did_reload
        mesh_data = session.get_world_mesh()
        return mesh_data, did_reload

    def on_live_success(result_payload):
        did_precompile = False
        did_reload = False
        mesh_data = result_payload
        if isinstance(result_payload, tuple) and len(result_payload) == 2 and isinstance(result_payload[1], bool):
            inner, did_precompile = result_payload
            if isinstance(inner, tuple) and len(inner) == 2 and isinstance(inner[1], bool):
                mesh_data, did_reload = inner
            else:
                mesh_data = inner

        if did_precompile or did_reload:
            try:
                reload_atlas_images(prefs)
            except Exception:
                pass

        target_root = root_container
        if region_chunks >= 1 and target_root is not None and hasattr(mesh_data, "active_regions"):
            from ...utils.mesh.ownership import ORIGIN_SYNC_WORLD
            from ...utils.world.streamer import start_region_stream
            from .meshing_props import sync_object_meshing_props

            info_suffix = " (Assets Hot-Reloaded)" if (did_precompile or did_reload) else ""

            def _finalize_live_regions(res: Dict[str, Any]) -> None:
                v_count, f_count = res["vertex_count"], res["face_count"]
                write_meshing_options_to_object(target_root, flags, log=logger)
                sync_object_meshing_props(target_root, flags, clear_dirty=True)
                for m_obj in res.get("mesh_objects") or ():
                    write_meshing_options_to_object(m_obj, flags, log=logger)
                props = getattr(target_root, "mozi_sync", None) or (
                    getattr(context.scene, "mozi_sync", None) if hasattr(context, "scene") else None
                )
                if props:
                    if hasattr(props, "suppress_meshing_dirty"):
                        props.suppress_meshing_dirty = True
                    try:
                        sync_meshing_options_to_target(props, flags, log=logger)
                        if hasattr(props, "meshing_dirty"):
                            props.meshing_dirty = False
                    finally:
                        if hasattr(props, "suppress_meshing_dirty"):
                            props.suppress_meshing_dirty = False
                    props.point_count = v_count
                    props.faces_count = f_count
                    props.last_update_info = (
                        f"Rebuilt {res['region_count']} regions: {v_count:,} v, {f_count:,} f{info_suffix}"
                    )

            if hasattr(mesh_data, "start_region_stream"):
                stream_res = start_region_stream(
                    target_root,
                    mesh_data,
                    region_chunks,
                    sync_point_cloud=True,
                    progressive=run_async,
                    prefs=prefs,
                    atlas=getattr(session, "atlas", None),
                    geometry_origin=ORIGIN_SYNC_WORLD,
                    container_type="SYNC",
                    clean_unused_slots=True,
                    expected_fingerprint=getattr(session, "manifest_fingerprint", None),
                    on_complete=_finalize_live_regions,
                    title=f"Rebuilding {target_root.name}",
                )
                if stream_res.get("streaming"):
                    write_meshing_options_to_object(target_root, flags, log=logger)
                    sync_object_meshing_props(target_root, flags, clear_dirty=True)
                    operator.report({"INFO"}, f"Streaming Live Sync region rebuild{info_suffix}...")
                else:
                    operator.report(
                        {"INFO"},
                        f"Live Sync rebuilt {stream_res['region_count']} regions{info_suffix}: "
                        f"{stream_res['vertex_count']:,} vertices, {stream_res['face_count']:,} faces",
                    )
            else:
                res = sync_regions_to_blender(
                    target_root,
                    mesh_data,
                    region_chunks,
                    prefs=prefs,
                    atlas=getattr(session, "atlas", None),
                    geometry_origin=ORIGIN_SYNC_WORLD,
                    container_type="SYNC",
                    sync_point_cloud=True,
                    clean_unused_slots=True,
                    expected_fingerprint=getattr(session, "manifest_fingerprint", None),
                )
                _finalize_live_regions(res)
                operator.report(
                    {"INFO"},
                    f"Live Sync rebuilt {res['region_count']} regions{info_suffix}: "
                    f"{res['vertex_count']:,} vertices, {res['face_count']:,} faces",
                )
            return

        if not mesh_data or mesh_data.vertex_count == 0:
            operator.report({"WARNING"}, "Voxel storage is empty or no geometry generated.")
            return

        if getattr(mesh_data, "profile", None) is not None:
            try:
                from ...bridge.diagnostics import record_operation_profile
                record_operation_profile("Rebuild World Mesh", mesh_data.profile)
            except Exception:
                pass

        if target_root is not None and (
            find_group_empty(target_root, ROLE_MESH_GROUP) is not None
            or find_group_empty(target_root, ROLE_CLOUD_GROUP) is not None
        ):
            clear_region_groups(target_root, clear_meshes=True, clear_clouds=True)
            world_obj = get_or_create_world_mesh_object(context, root_container=target_root)
        else:
            world_obj = world_mesh_obj or get_or_create_world_mesh_object(context, root_container=target_root)
        storage = session.get_storage()
        v_count, f_count = update_world_mesh(
            world_obj,
            mesh_data,
            storage=storage,
            sync_point_cloud=True,
            atlas=getattr(session, "atlas", None),
            session=session,
            prefs=prefs,
            clean_unused_slots=True,
        )
        write_meshing_options_to_object(world_obj, flags, log=logger)
        from .meshing_props import sync_object_meshing_props
        if target_root is not None:
            write_meshing_options_to_object(target_root, flags, log=logger)
            sync_object_meshing_props(target_root, flags, clear_dirty=True)
        else:
            sync_object_meshing_props(world_obj, flags, clear_dirty=True)
        root_obj = target_root or world_obj
        props = getattr(root_obj, "mozi_sync", None) or (getattr(context.scene, "mozi_sync", None) if hasattr(context, "scene") else None)
        info_suffix = " (Assets Hot-Reloaded)" if (did_precompile or did_reload) else ""
        if props:
            if hasattr(props, "suppress_meshing_dirty"):
                props.suppress_meshing_dirty = True
            try:
                sync_meshing_options_to_target(props, flags, log=logger)
                if hasattr(props, "meshing_dirty"):
                    props.meshing_dirty = False
            finally:
                if hasattr(props, "suppress_meshing_dirty"):
                    props.suppress_meshing_dirty = False
            props.point_count = v_count
            props.faces_count = f_count
            props.last_update_info = f"Rebuilt World Mesh: {v_count:,} vertices, {f_count:,} faces{info_suffix}"
        operator.report({"INFO"}, f"Live Sync mesh rebuilt{info_suffix}: {v_count:,} vertices, {f_count:,} faces")

    if not run_async:
        try:
            did_precomp = False
            if needs_precompile:
                ensure_pipeline_assets_ready_sync(prefs)
                did_precomp = True
            inner = do_live_rebuild()
            on_live_success((inner, did_precomp))
            return {"FINISHED"}
        except Exception as e:
            operator.report({"ERROR"}, f"Failed rebuilding live sync mesh: {e}")
            return {"CANCELLED"}

    task = AsyncTask(
        target=run_task_with_asset_guard,
        kwargs={
            "target_func": do_live_rebuild,
            "target_kwargs": {},
            "prefs": prefs_snapshot,
            "task_title": "Rebuilding World Mesh",
            "asset_context": asset_context,
        },
    )
    reporter = BlenderProgressReporter(context=context, total=100, title="Rebuilding World Mesh")
    operator._runner = ModalTaskRunner(
        operator=operator,
        context=context,
        task=task,
        reporter=reporter,
        on_success=on_live_success,
        title="Rebuilding World Mesh",
    )
    return operator._runner.start()


def _handle_cloud_success(
    operator,
    result_tuple,
    context,
    prefs,
    root_container,
    world_mesh_obj,
    ctx_data,
    flags,
    session_key,
):
    mesh_or_world, elapsed_ms, storage = unpack_cloud_rebuild_result(result_tuple, prefs)
    region_chunks = parse_region_chunks(flags.get("region_chunks", "4"), default=0)

    # Region-partitioned rebuild path (dual sub-containers under root_container)
    if (
        region_chunks >= 1
        and root_container is not None
        and mesh_or_world is not None
        and hasattr(mesh_or_world, "active_regions")
    ):
        prev_rc = parse_region_chunks(
            root_container.get("mtk_region_chunks") if hasattr(root_container, "get") else None,
            default=0,
        )
        granularity_changed = (
            prev_rc != region_chunks
            or find_group_empty(root_container, ROLE_CLOUD_GROUP) is None
        )
        c_type = (
            str(root_container.get("mtk:container_type", "SAVE"))
            if hasattr(root_container, "get")
            else "SAVE"
        )
        dyn_entities = get_world_session_dynamic_entity_atlases(session_key) if session_key else None
        pkg_reader = ctx_data.get("package_reader")
        region_material_binder = None
        if pkg_reader is not None:
            from ...utils.scene.materials import bind_scene_materials

            def _bind_scene_region(m_obj, m_data):
                bind_scene_materials(
                    m_obj,
                    reader=pkg_reader,
                    scene_name=root_container.name if root_container else "Scene",
                    atlas=ctx_data["atlas"],
                    prefs=prefs,
                    used_chunk_ids=m_data.used_materials(),
                    dynamic_entity_atlases=dyn_entities,
                )

            region_material_binder = _bind_scene_region

        from .meshing_props import sync_object_meshing_props
        from ...utils.world.streamer import start_region_stream

        def _finalize_offline_regions(res: Dict[str, Any]) -> None:
            write_meshing_options_to_object(root_container, flags, log=logger)
            sync_object_meshing_props(root_container, flags, clear_dirty=True)
            for m_obj in res.get("mesh_objects") or ():
                write_meshing_options_to_object(m_obj, flags, log=logger)
            for props_attr in ("mozi_save", "mozi_sync"):
                props = getattr(root_container, props_attr, None)
                if props is not None and hasattr(props, "weld_mode"):
                    try:
                        if hasattr(props, "suppress_dirty"):
                            props.suppress_dirty = True
                        sync_meshing_options_to_target(props, flags, log=logger)
                        if hasattr(props, "is_dirty"):
                            props.is_dirty = False
                    except Exception:
                        pass
                    finally:
                        if hasattr(props, "suppress_dirty"):
                            props.suppress_dirty = False
            try:
                from ...bridge.diagnostics import append_stage_to_last_profile
                append_stage_to_last_profile("blender_mesh_injection", res["inject_ms"], res["vertex_count"])
                append_stage_to_last_profile("blender_material_binding", res["materials_ms"], res["region_count"])
            except Exception:
                pass
            for m_obj in res.get("mesh_objects") or ():
                apply_rebuilt_mesh_biomes(m_obj, root_container, storage)

        progressive = bool(getattr(operator, "run_async", True))
        if hasattr(mesh_or_world, "start_region_stream"):
            res = start_region_stream(
                root_container,
                mesh_or_world,
                region_chunks,
                sync_point_cloud=granularity_changed,
                progressive=progressive,
                prefs=prefs,
                atlas=ctx_data["atlas"],
                dynamic_entity_atlases=dyn_entities,
                geometry_origin=ORIGIN_VOXEL,
                container_type=c_type,
                clean_unused_slots=True,
                expected_fingerprint=ctx_data.get("cache_fingerprint"),
                custom_material_binder=region_material_binder,
                on_complete=_finalize_offline_regions,
                title=f"Rebuilding {root_container.name}",
            )
            if res.get("streaming"):
                write_meshing_options_to_object(root_container, flags, log=logger)
                sync_object_meshing_props(root_container, flags, clear_dirty=True)
                operator.report({"INFO"}, f"Streaming region rebuild for {root_container.name}...")
                return
        else:
            res = sync_regions_to_blender(
                root_container,
                mesh_or_world,
                region_chunks,
                prefs=prefs,
                atlas=ctx_data["atlas"],
                dynamic_entity_atlases=dyn_entities,
                geometry_origin=ORIGIN_VOXEL,
                container_type=c_type,
                sync_point_cloud=granularity_changed,
                clean_unused_slots=True,
                expected_fingerprint=ctx_data.get("cache_fingerprint"),
                custom_material_binder=region_material_binder,
            )
            _finalize_offline_regions(res)

        operator.report(
            {"INFO"},
            f"Rebuilt {res['region_count']} regions ({res['face_count']:,} faces) in "
            f"{format_timing(elapsed_ms, operation='Rebuild World Mesh')}",
        )
        return

    mesh_data = mesh_or_world
    if mesh_data is not None and getattr(mesh_data, "profile", None) is not None:
        try:
            from ...bridge.diagnostics import record_operation_profile
            record_operation_profile("Rebuild World Mesh", mesh_data.profile)
        except Exception:
            pass

    # Switching from Region mode -> Unified mode: tear down sub-containers and restore flat layout
    switched_from_regions = (
        root_container is not None
        and (
            find_group_empty(root_container, ROLE_MESH_GROUP) is not None
            or find_group_empty(root_container, ROLE_CLOUD_GROUP) is not None
        )
    )
    if switched_from_regions:
        clear_region_groups(root_container, clear_meshes=True, clear_clouds=True)
        world_mesh_obj = get_or_create_container_mesh(context, root_container)
        if storage is not None:
            try:
                from ...utils.point_cloud.hierarchy import ensure_voxel_child_cloud
                ensure_voxel_child_cloud(
                    parent_obj=root_container,
                    storage=storage,
                    origin_centered=flags.get("origin_centered", True),
                    initial_hidden=True,
                )
            except Exception as exc:
                logger.warning("Failed restoring flat voxel cloud when switching to Unified mode: %s", exc)

    if world_mesh_obj is None and root_container is not None:
        world_mesh_obj = get_or_create_container_mesh(context, root_container)

    if not world_mesh_obj or not hasattr(world_mesh_obj, "data"):
        operator.report({"WARNING"}, "No mesh object available to receive geometry.")
        return

    t0_inj = time.perf_counter()
    inject_mesh_data(
        mesh_data,
        world_mesh_obj.data,
        update_topology=True,
        update_normals=False,
    )
    inj_ms = (time.perf_counter() - t0_inj) * 1000.0

    t0_mat = time.perf_counter()
    used_chunk_ids = mesh_data.used_materials()
    dyn_entities = get_world_session_dynamic_entity_atlases(session_key) if session_key else None
    pkg_reader = ctx_data.get("package_reader")

    if pkg_reader is not None:
        from ...utils.scene.materials import bind_scene_materials
        bind_scene_materials(
            world_mesh_obj,
            reader=pkg_reader,
            scene_name=root_container.name if root_container else "Scene",
            atlas=ctx_data["atlas"],
            prefs=prefs,
            used_chunk_ids=used_chunk_ids,
            dynamic_entity_atlases=dyn_entities,
        )
    else:
        materials_are_slots = getattr(mesh_data, "materials_are_slots", False)
        face_mats_mv = (
            mesh_data.face_materials_memoryview()
            if hasattr(mesh_data, "face_materials_memoryview")
            else None
        )
        ensure_world_materials(
            world_mesh_obj,
            prefs=prefs,
            atlas=ctx_data["atlas"],
            used_chunk_ids=used_chunk_ids,
            dynamic_entity_atlases=dyn_entities,
            clean_unused_slots=True,
            material_indices_are_slots=materials_are_slots,
            expected_fingerprint=ctx_data.get("cache_fingerprint"),
            face_materials_mv=face_mats_mv,
            material_indices_are_raw_chunk_ids=not materials_are_slots,
        )
    mat_ms = (time.perf_counter() - t0_mat) * 1000.0

    write_meshing_options_to_object(world_mesh_obj, flags, log=logger)
    from .meshing_props import sync_object_meshing_props
    if root_container is not None:
        write_meshing_options_to_object(root_container, flags, log=logger)
        sync_object_meshing_props(root_container, flags, clear_dirty=True)
    else:
        sync_object_meshing_props(world_mesh_obj, flags, clear_dirty=True)
        for props_attr in ("mozi_save", "mozi_sync"):
            props = getattr(root_container, props_attr, None)
            if props is not None and hasattr(props, "weld_mode"):
                try:
                    if hasattr(props, "suppress_dirty"):
                        props.suppress_dirty = True
                    sync_meshing_options_to_target(props, flags, log=logger)
                    if hasattr(props, "is_dirty"):
                        props.is_dirty = False
                except Exception:
                    pass
                finally:
                    if hasattr(props, "suppress_dirty"):
                        props.suppress_dirty = False

    try:
        from ...bridge.diagnostics import append_stage_to_last_profile
        from ...bridge.mesh import get_last_injection_sub_stages
        append_stage_to_last_profile(
            "blender_mesh_injection",
            inj_ms,
            getattr(mesh_data, "vertex_count", None),
            sub_stages=get_last_injection_sub_stages(),
        )
        append_stage_to_last_profile("blender_material_binding", mat_ms, len(used_chunk_ids) if used_chunk_ids else None)
    except Exception:
        pass

    apply_rebuilt_mesh_biomes(world_mesh_obj, root_container, storage)

    poly_cnt = len(world_mesh_obj.data.polygons) if hasattr(world_mesh_obj.data, "polygons") else 0
    operator.report(
        {"INFO"},
        f"Rebuilt voxel mesh: {poly_cnt:,} faces in "
        f"{format_timing(elapsed_ms, operation='Rebuild World Mesh')}",
    )


def _launch_cloud_rebuild(
    operator,
    context,
    prefs,
    cloud_data,
    root_container,
    world_mesh_obj,
    cloud_obj,
    flags,
    ctx_data,
    did_precompile,
):
    session_key = (
        getattr(root_container, "name", None)
        or (root_container.get("mozi_save_uuid") if root_container and hasattr(root_container, "get") else None)
        or (getattr(world_mesh_obj, "name", None))
        or (getattr(cloud_obj, "name", "global_cloud"))
    )

    def do_cloud_rebuild(progress_callback=None):
        did_deferred_precompile = False
        if ctx_data.get("deferred_precompile"):
            fresh_mesh_ctx = prepare_world_mesh_context(
                ctx_data.get("prefs_snapshot") or prefs,
                enable_animated_textures=flags["anim_tex_enabled"],
            )
            ctx_data["model_db"] = fresh_mesh_ctx["model_db"]
            ctx_data["atlas"] = fresh_mesh_ctx["atlas"]
            ctx_data["biome_resolver"] = fresh_mesh_ctx["biome_resolver"]
            ctx_data["colormaps"] = fresh_mesh_ctx.get("colormaps")
            ctx_data["ctm_solver"] = fresh_mesh_ctx["ctm_solver"]
            ctx_data["mesh_context"] = fresh_mesh_ctx
            ctx_data["cache_fingerprint"] = fresh_mesh_ctx["cache_fingerprint"]
            ctx_data["cache_timestamp"] = fresh_mesh_ctx["cache_timestamp"]
            did_deferred_precompile = True

        storage = cloud_data if not hasattr(cloud_data, "to_storage") else cloud_data.to_storage()
        worker_prefs = ctx_data.get("prefs_snapshot") or prefs
        unknown_strat = getattr(worker_prefs, "unknown_block_strategy", "FALLBACK_CUBE") if worker_prefs is not None else "FALLBACK_CUBE"
        ctm_solver = ctx_data["ctm_solver"] if flags.get("enable_ctm", True) else None
        use_regions = (
            parse_region_chunks(flags.get("region_chunks", "4"), default=0) >= 1
            and root_container is not None
        )
        mesh_or_world, elapsed_ms = mesh_voxel_storage(
            storage=storage,
            model_db=ctx_data["model_db"],
            atlas=ctx_data["atlas"],
            biome_resolver=ctx_data["biome_resolver"],
            colormaps=ctx_data["colormaps"],
            ctm_solver=ctm_solver,
            prefs=worker_prefs,
            enable_ao=flags["enable_ao"],
            mesh_fluids=flags["mesh_fluids"],
            weld_mode=flags["weld_mode"],
            origin_centered=flags["origin_centered"],
            num_threads=ctx_data["num_threads"],
            progress_callback=progress_callback,
            world_session_key=session_key,
            force_rebuild=did_precompile or did_deferred_precompile,
            enable_animated_textures=flags["anim_tex_enabled"],
            smooth_biome_blend=flags["smooth_biome_blend"],
            enable_greedy_meshing=flags["enable_greedy_meshing"],
            skin_cache_dir=ctx_data["mesh_context"].get("skin_cache_dir"),
            cache_fingerprint=ctx_data["cache_fingerprint"],
            cache_timestamp=ctx_data["cache_timestamp"],
            resolve_prefs=False,
            resolve_ctm=False,
            unknown_block_strategy=unknown_strat,
            sections_only=use_regions,
        )
        return mesh_or_world, elapsed_ms, storage

    def on_cloud_success(result_tuple):
        _handle_cloud_success(
            operator=operator,
            result_tuple=result_tuple,
            context=context,
            prefs=prefs,
            root_container=root_container,
            world_mesh_obj=world_mesh_obj,
            ctx_data=ctx_data,
            flags=flags,
            session_key=session_key,
        )

    if not getattr(operator, "run_async", True):
        try:
            res = do_cloud_rebuild()
            on_cloud_success(res)
            return {"FINISHED"}
        except Exception as e:
            operator.report({"ERROR"}, f"Remeshing failed: {e}")
            return {"CANCELLED"}

    task = AsyncTask(
        target=run_task_with_asset_guard,
        kwargs={
            "target_func": do_cloud_rebuild,
            "target_kwargs": {},
            "prefs": ctx_data.get("prefs_snapshot") or prefs,
            "task_title": "Rebuilding Voxel Mesh",
            "asset_context": ctx_data["asset_context"],
        },
    )
    reporter = BlenderProgressReporter(context=context, total=100, title="Rebuilding Voxel Mesh")
    operator._runner = ModalTaskRunner(
        operator=operator,
        context=context,
        task=task,
        reporter=reporter,
        on_success=on_cloud_success,
        title="Rebuilding Voxel Mesh",
    )
    return operator._runner.start()


@register_menu_item(views=["object", "mesh"], label="Rebuild Voxel Mesh")
class MOZI_OT_rebuild_mesh(bpy.types.Operator, CommonMeshingOptionsMixin):
    """
    Reconstruct voxel surface mesh with manifold topology, smooth AO, fluids, and atlas shaders.
    Unified operator supporting Live Sync world sessions, Save containers, and Voxel Point Clouds.
    """

    bl_idname = "mozi.rebuild_mesh"
    bl_label = "Rebuild Voxel Mesh"
    bl_description = "Unified rebuild of voxel surface geometry from Live Sync, Save container, or Point Cloud"
    bl_options = {"REGISTER"}

    run_async: bpy.props.BoolProperty(
        name="Run Asynchronously",
        description="Run calculation in non-blocking background thread with live status bar progress",
        default=True,
        options={"HIDDEN"},
    )

    target_container: bpy.props.StringProperty(
        name="Target Container",
        description="Name of the root container to rebuild",
        default="",
        options={"HIDDEN"},
    )

    _runner: Optional[Any] = None
    _unknown_blocks: List[str] = []
    _dialog_confirmed: bool = False

    def invoke(self, context, event):
        self._dialog_confirmed = False
        return self.execute(context)

    def cancel(self, context):
        self._dialog_confirmed = False
        self._unknown_blocks = []

    def draw(self, context):
        prefs = get_prefs(context)
        unknown = getattr(self, "_unknown_blocks", [])
        draw_unknown_blocks_dialog(self.layout, unknown, prefs)

    @classmethod
    def poll(cls, context):
        if not context:
            return False

        root_container, world_mesh, cloud_obj, source_type = resolve_mesh_rebuild_targets(context)
        if source_type == "NONE":
            return False

        if source_type in ("SAVE", "SYNC", "SCENE") and world_mesh is not None:
            if classify_origin(world_mesh) == ORIGIN_EXTERNAL:
                return False

        if source_type == "SCENE":
            return cloud_obj is not None

        prefs = get_prefs(context)
        can_run, reason = can_execute_asset_pipeline(prefs)
        if not can_run:
            if hasattr(cls, "poll_message_set"):
                cls.poll_message_set(reason)
            return False

        if source_type == "SYNC":
            if _live_session_matches_container(context, root_container, get_session_fn=get_sync_bridge_session):
                return True
            return cloud_obj is not None

        if source_type == "SAVE":
            return cloud_obj is not None

        if source_type == "CLOUD":
            return cloud_obj is not None and world_mesh is not None

        return False

    def execute(self, context):
        prefs = get_prefs(context)
        target_name = getattr(self, "target_container", "")
        if target_name and hasattr(bpy, "data") and hasattr(bpy.data, "objects") and target_name in bpy.data.objects:
            root_container, world_mesh_obj, cloud_obj, source_type = _resolve_mesh_rebuild_targets_from_root(
                bpy.data.objects[target_name]
            )
        else:
            root_container, world_mesh_obj, cloud_obj, source_type = resolve_mesh_rebuild_targets(context)
        if source_type == "NONE" or (world_mesh_obj is None and cloud_obj is None and root_container is None):
            self.report({"WARNING"}, "No valid Live Sync, Save container, or Voxel Point Cloud found.")
            return {"CANCELLED"}

        if source_type != "SCENE":
            can_run, reason = can_execute_asset_pipeline(prefs)
            if not can_run:
                self.report({"WARNING"}, reason)
                return {"CANCELLED"}

        status = check_asset_cache_status(prefs)

        saved_mode = getattr(context, "mode", "OBJECT")
        if saved_mode != "OBJECT" and hasattr(bpy.ops, "object") and hasattr(bpy.ops.object, "mode_set"):
            try:
                bpy.ops.object.mode_set(mode="OBJECT")
            except Exception:
                pass

        # Branch A: Active Live Sync session
        session = get_sync_bridge_session() if callable(get_sync_bridge_session) else None
        use_live_session = False
        if source_type == "SYNC" and session and getattr(session, "is_active", False):
            active_c_name = getattr(context.scene, "mozi_active_sync_container_name", "") if hasattr(context, "scene") else ""
            if not root_container or not active_c_name or root_container.name == active_c_name:
                use_live_session = True

        if use_live_session:
            return _execute_live_rebuild(self, context, prefs, status, session, root_container, world_mesh_obj)

        # Branch B: Remesh from companion Voxel Point Cloud
        if source_type != "SCENE" and status in ("NO_PACKS", "NO_VANILLA"):
            self.report({"WARNING"}, reason)
            return {"CANCELLED"}
        if cloud_obj is None:
            self.report({"WARNING"}, "Associated Voxel Point Cloud is required for offline mesh reconstruction.")
            return {"CANCELLED"}

        # Fast path: incremental dirty-region rebuild when granularity is unchanged and a warm
        # Rust VoxelWorld session already exists (avoids re-extracting untouched region clouds).
        flags = resolve_rebuild_flags(self, root_container, world_mesh_obj, prefs)
        target_rc = parse_region_chunks(flags.get("region_chunks", "4"), default=0)
        if (
            target_rc >= 1
            and root_container is not None
            and status == "READY"
            and source_type != "SCENE"
        ):
            prev_rc = parse_region_chunks(
                root_container.get("mtk_region_chunks") if hasattr(root_container, "get") else None,
                default=0,
            )
            if prev_rc == target_rc:
                inc_session_key = (
                    getattr(root_container, "name", None)
                    or (root_container.get("mozi_save_uuid") if hasattr(root_container, "get") else None)
                )
                if inc_session_key:
                    expected_cfg = None
                    try:
                        from ...bridge.engine import get_libmtk
                        mtk = get_libmtk()
                        if mtk is not None and hasattr(mtk, "MesherConfig"):
                            unknown_strat = (
                                getattr(prefs, "unknown_block_strategy", "FALLBACK_CUBE")
                                if prefs is not None
                                else "FALLBACK_CUBE"
                            )
                            expected_cfg = mtk.MesherConfig(
                                coordinate_system="z_up",
                                origin_centered=bool(flags["origin_centered"]),
                                weld_mode=str(flags["weld_mode"]),
                                enable_ao=bool(flags["enable_ao"]),
                                mesh_fluids=bool(flags["mesh_fluids"]),
                                enable_animated_textures=bool(flags["anim_tex_enabled"]),
                                smooth_biome_blend=bool(flags["smooth_biome_blend"]),
                                enable_greedy_meshing=bool(flags["enable_greedy_meshing"]),
                                unknown_block_strategy=str(unknown_strat).lower(),
                                ctm_solver=None if not flags.get("enable_ctm", True) else None,
                            )
                    except Exception:
                        expected_cfg = None

                    # Also check CTM toggle explicitly if MesherConfig didn't attach a solver
                    inc_allowed = True
                    prev_ctm = (
                        bool(root_container.get("mtk_enable_ctm", True))
                        if hasattr(root_container, "get")
                        else True
                    )
                    if prev_ctm != bool(flags.get("enable_ctm", True)):
                        inc_allowed = False

                    inc_res = (
                        try_incremental_region_cloud_rebuild(
                            root_container,
                            inc_session_key,
                            target_rc,
                            context=context,
                            prefs=prefs,
                            expected_config=expected_cfg,
                            geometry_origin=ORIGIN_VOXEL,
                            container_type=source_type,
                        )
                        if inc_allowed
                        else None
                    )
                    if inc_res is not None:
                        write_meshing_options_to_object(root_container, flags, log=logger)
                        from .meshing_props import sync_object_meshing_props
                        sync_object_meshing_props(root_container, flags, clear_dirty=True)
                        for m_obj in inc_res.get("updated_objects") or ():
                            write_meshing_options_to_object(m_obj, flags, log=logger)
                            apply_rebuilt_mesh_biomes(m_obj, root_container, None)
                        self.report(
                            {"INFO"},
                            f"Incrementally rebuilt {inc_res['updated_count']} dirty region(s) "
                            f"({inc_res['face_count']:,} total faces) in "
                            f"{inc_res['core_ms'] + inc_res['inject_ms'] + inc_res['materials_ms']:.1f}ms",
                        )
                        return {"FINISHED"}

        # Support multi-region companion point clouds under root_container
        region_clouds = iter_world_cloud_children(root_container) if root_container is not None else []
        if len(region_clouds) > 1:
            cloud_data = extract_merged_storage_from_root(root_container)
            if cloud_data is None:
                self.report({"ERROR"}, "Failed to extract merged voxel storage from region point clouds.")
                return {"CANCELLED"}
        else:
            cloud_data = extract_voxel_point_cloud(cloud_obj)
            if cloud_data is None:
                self.report({"ERROR"}, "Failed to extract voxel point cloud data from companion object.")
                return {"CANCELLED"}

            if len(cloud_data) == 0:
                if world_mesh_obj and hasattr(world_mesh_obj, "data") and hasattr(world_mesh_obj.data, "clear_geometry"):
                    world_mesh_obj.data.clear_geometry()
                self.report({"INFO"}, "Voxel cloud is empty; cleared mesh geometry.")
                return {"FINISHED"}

        prep = prepare_rebuild_asset_context(
            root_container=root_container,
            source_type=source_type,
            status=status,
            prefs=prefs,
            anim_tex_enabled=flags["anim_tex_enabled"],
            origin_centered=flags["origin_centered"],
            report_fn=self.report,
            allow_defer_precompile=bool(getattr(self, "run_async", True)),
        )
        if prep is None:
            return {"CANCELLED"}
        ctx_data, did_precompile = prep

        if not ctx_data.get("deferred_precompile"):
            proceed, dialog_res = check_unknown_blocks(self, context, cloud_data, ctx_data, prefs)
            if not proceed:
                return dialog_res

        return _launch_cloud_rebuild(
            operator=self,
            context=context,
            prefs=prefs,
            cloud_data=cloud_data,
            root_container=root_container,
            world_mesh_obj=world_mesh_obj,
            cloud_obj=cloud_obj,
            flags=flags,
            ctx_data=ctx_data,
            did_precompile=did_precompile,
        )

    def modal(self, context, event):
        if self._runner is not None:
            return self._runner.modal(event)
        return {"FINISHED"}
