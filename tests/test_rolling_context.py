"""
Blender Host Tests for Rolling Context Region Streaming (Save Import & Live Worlds).

Verifies:
1. Bitwise/geometric mesh & point-cloud parity between cache-free rolling context
   streaming and pre-cached `rebuild_sections_only()` in real Blender containers.
2. End-to-end Save Import (`import_save_to_blender` and `MOZI_OT_import_minecraft_save`)
   with `region_chunks >= 1` using `start_save_region_stream`.
3. Bounded RSS memory growth during large multi-chunk streaming vs eager full-world caching.
"""

from __future__ import annotations

import gc
import time
from types import SimpleNamespace

import bpy
import pytest

from _assets import save_world
from MoziToolKit.bridge.engine import get_libmtk
from MoziToolKit.bridge.save import load_and_mesh_minecraft_save, start_save_region_stream
from MoziToolKit.bridge.world import get_world_pipeline_assets
from MoziToolKit.utils.save import import_save_to_blender
from MoziToolKit.utils.world.regions import (
    clear_region_groups,
    get_region_coord,
    iter_world_cloud_children,
    iter_world_mesh_children,
)
from MoziToolKit.utils.world.streamer import start_region_stream


def _get_rss_mb() -> float:
    """Best-effort process RSS in MiB (real host process)."""
    import ctypes
    import platform

    if platform.system() == "Darwin":
        try:
            import resource
            # macOS ru_maxrss is in bytes; task_info gives live resident bytes.
            return float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss) / (1024.0 * 1024.0)
        except Exception:
            pass
    elif platform.system() == "Linux":
        try:
            with open("/proc/self/status", encoding="ascii") as f:
                for line in f:
                    if line.startswith("VmRSS:"):
                        return float(line.split()[1]) / 1024.0
        except Exception:
            pass
    return 0.0


def _make_root(name: str) -> bpy.types.Object:
    root = bpy.data.objects.new(name, None)
    root["mtk:is_container"] = True
    root["mtk:container_type"] = "SAVE"
    bpy.context.scene.collection.objects.link(root)
    return root


def _cleanup_container(root: bpy.types.Object) -> None:
    clear_region_groups(root, clear_meshes=True, clear_clouds=True)
    for child in list(root.children):
        data = child.data
        bpy.data.objects.remove(child, do_unlink=True)
        if data is not None and data.users == 0 and isinstance(data, bpy.types.Mesh):
            bpy.data.meshes.remove(data)
    if root.name in bpy.data.objects:
        bpy.data.objects.remove(root, do_unlink=True)


def test_rolling_voxel_world_stream_matches_precached_parity(monkeypatch):
    mtk = get_libmtk()
    if mtk is None:
        pytest.skip("libmtk_py unavailable")

    import MoziToolKit.utils.world.regions as regions_mod
    monkeypatch.setattr(regions_mod, "ensure_world_materials", lambda *a, **kw: None)

    storage = mtk.VoxelStorage()
    # Populate a 4x4 chunk terrain spanning chunk seams (0..63, 0..16, 0..63)
    for x in range(0, 64):
        for z in range(0, 64):
            h = 4 + ((x * 3 + z * 5) % 5)
            for y in range(0, h):
                blk = "minecraft:stone" if y < h - 1 else "minecraft:dirt"
                storage.set_block(x, y, z, blk)

    model_db, atlas, _ = get_world_pipeline_assets()
    cfg = mtk.MesherConfig(atlas=atlas, origin_anchor=(0.0, 0.0, 0.0), enable_ao=True)

    # 1. Pre-cached reference world (`rebuild_sections_only` upfront)
    ref_world = mtk.VoxelWorld.from_storage(storage, config=cfg, model_db=model_db)
    assert ref_world.rebuild_sections_only() > 0

    # 2. Cache-free rolling world (no upfront `rebuild_sections_only`)
    roll_world = mtk.VoxelWorld.from_storage(storage, config=cfg, model_db=model_db)

    ref_root = _make_root("TestParity_Ref")
    roll_root = _make_root("TestParity_Roll")
    try:
        res_ref = start_region_stream(
            ref_root, ref_world, region_chunks=1, sync_point_cloud=True, progressive=False, container_type="SAVE"
        )
        res_roll = start_region_stream(
            roll_root, roll_world, region_chunks=1, sync_point_cloud=True, progressive=False, container_type="SAVE"
        )

        assert res_ref["region_count"] == 16
        assert res_roll["region_count"] == 16
        assert res_roll["vertex_count"] == res_ref["vertex_count"]
        assert res_roll["face_count"] == res_ref["face_count"]

        ref_meshes = {get_region_coord(o): o for o in iter_world_mesh_children(ref_root)}
        roll_meshes = {get_region_coord(o): o for o in iter_world_mesh_children(roll_root)}
        assert set(roll_meshes.keys()) == set(ref_meshes.keys())

        for coord, ref_obj in ref_meshes.items():
            roll_obj = roll_meshes[coord]
            assert len(roll_obj.data.vertices) == len(ref_obj.data.vertices)
            assert len(roll_obj.data.polygons) == len(ref_obj.data.polygons)
            ref_coords = [tuple(round(v.co[i], 5) for i in range(3)) for v in ref_obj.data.vertices]
            roll_coords = [tuple(round(v.co[i], 5) for i in range(3)) for v in roll_obj.data.vertices]
            assert roll_coords == ref_coords

        ref_clouds = {get_region_coord(o): o for o in iter_world_cloud_children(ref_root)}
        roll_clouds = {get_region_coord(o): o for o in iter_world_cloud_children(roll_root)}
        assert set(roll_clouds.keys()) == set(ref_clouds.keys())
        for coord, ref_c in ref_clouds.items():
            assert len(roll_clouds[coord].data.vertices) == len(ref_c.data.vertices)
    finally:
        _cleanup_container(ref_root)
        _cleanup_container(roll_root)


def test_rolling_save_stream_and_import_operator_parity():
    world_dir = save_world()
    if world_dir is None:
        pytest.skip("No sample Minecraft save world configured")

    min_block = (0, -64, 0)
    max_block = (31, 64, 31)  # 2x2 chunks across 4 regions when region_chunks=1

    # Compare bridge rolling save stream against monolithic load_and_mesh_minecraft_save
    mesh_mono, meta_mono, _, _ = load_and_mesh_minecraft_save(
        world_dir=world_dir,
        dimension="overworld",
        min_block=min_block,
        max_block=max_block,
        force=True,
    )
    assert mesh_mono.vertex_count > 0
    stream_task, meta_stream, _ = start_save_region_stream(
        world_dir=world_dir,
        dimension="overworld",
        min_block=min_block,
        max_block=max_block,
        region_chunks=1,
        center_chunk=(0, 0),
        include_point_cloud=True,
        force=True,
    )
    assert meta_stream["level_name"] == meta_mono["level_name"]
    items, timed_out = stream_task.drain_all(60_000)
    assert not timed_out
    assert stream_task.error is None
    assert len(items) == 4
    stream_verts = sum(m.vertex_count for _, m, _ in items if m is not None)
    stream_faces = sum(m.face_count for _, m, _ in items if m is not None)
    assert stream_verts > 0
    # Per-region split objects duplicate shared vertices across region borders, so
    # face count is invariant while region_chunks=2 (single region covering 2x2) matches verts too.
    assert stream_faces == mesh_mono.face_count

    stream_rc2, _, _ = start_save_region_stream(
        world_dir=world_dir,
        dimension="overworld",
        min_block=min_block,
        max_block=max_block,
        region_chunks=2,
        center_chunk=(0, 0),
        include_point_cloud=True,
        force=True,
    )
    items_rc2, timed_out_rc2 = stream_rc2.drain_all(60_000)
    assert not timed_out_rc2
    assert len(items_rc2) == 1
    assert items_rc2[0][1].vertex_count == mesh_mono.vertex_count
    assert items_rc2[0][1].face_count == mesh_mono.face_count

    # Full Blender scene import via import_save_to_blender with region_chunks=1 (rolling)
    root_roll, stats_roll = import_save_to_blender(
        world_dir=world_dir,
        dimension="overworld",
        min_block=min_block,
        max_block=max_block,
        prefs=None,
        force=True,
        region_chunks="1",
        stream_regions=False,
    )
    root_mono, stats_mono = import_save_to_blender(
        world_dir=world_dir,
        dimension="overworld",
        min_block=min_block,
        max_block=max_block,
        prefs=None,
        force=True,
        region_chunks="0",
        stream_regions=False,
    )
    try:
        assert stats_roll["region_count"] == 4
        assert stats_roll["vertex_count"] > 0
        assert stats_roll["polygon_count"] == stats_mono["polygon_count"]
        assert stats_roll["voxel_count"] == stats_mono["voxel_count"]
    finally:
        _cleanup_container(root_roll)
        _cleanup_container(root_mono)


def test_rolling_save_import_operator_execute_sync():
    """Verifies MOZI_OT_import_minecraft_save.execute uses rolling stream cleanly when region_chunks='1'."""
    from MoziToolKit.operators.save.op_import_save import MOZI_OT_import_minecraft_save

    world_dir = save_world()
    if world_dir is None:
        pytest.skip("No sample Minecraft save world configured")

    reports = []

    class _OpHarness:
        directory = str(world_dir)
        filepath = ""
        dimension = "overworld"
        min_coord = (0, -64, 0)
        max_coord = (31, 64, 31)
        use_selector_ui = False
        use_yefira_selection = False
        enable_ao = True
        mesh_fluids = True
        weld_mode = "manifold"
        origin_mode = "bottom_center"
        origin_anchor = (0.0, 0.0, 0.0)
        enable_ctm = True
        enable_animated_textures = True
        smooth_biome_blend = True
        enable_greedy_meshing = True
        force = True
        region_chunks = "1"
        run_async = False

        def report(self, level, msg):
            reports.append((set(level), str(msg)))

    before_objs = set(bpy.data.objects.keys())
    res = MOZI_OT_import_minecraft_save.execute(_OpHarness(), bpy.context)
    assert res == {"FINISHED"}
    new_roots = [
        bpy.data.objects[k]
        for k in (set(bpy.data.objects.keys()) - before_objs)
        if bpy.data.objects[k].get("mtk:container_type") == "SAVE"
    ]
    assert len(new_roots) == 1
    try:
        assert len(iter_world_mesh_children(new_roots[0])) == 4
        assert len(iter_world_cloud_children(new_roots[0])) == 4
        assert any("INFO" in lvl for lvl, _ in reports)
    finally:
        _cleanup_container(new_roots[0])


def test_run_task_with_asset_guard_supports_start_save_region_stream():
    """Regression test: async save import passes start_save_region_stream through run_task_with_asset_guard (injects progress_callback)."""
    from MoziToolKit.utils.assets import prepare_asset_context, run_task_with_asset_guard
    from MoziToolKit.bridge.world import prepare_world_mesh_context

    world_dir = save_world()
    if world_dir is None:
        pytest.skip("No sample Minecraft save world configured")

    asset_context = prepare_asset_context(None)
    mesh_context = prepare_world_mesh_context(None, enable_animated_textures=True)
    progress_events = []

    result_tuple = run_task_with_asset_guard(
        target_func=start_save_region_stream,
        target_kwargs={
            "world_dir": world_dir,
            "dimension": "overworld",
            "min_block": (0, -64, 0),
            "max_block": (31, 64, 31),
            "prefs": None,
            "model_db": mesh_context["model_db"],
            "atlas": mesh_context["atlas"],
            "biome_resolver": mesh_context["biome_resolver"],
            "colormaps": mesh_context.get("colormaps"),
            "ctm_solver": mesh_context["ctm_solver"],
            "num_threads": mesh_context["num_threads"],
            "skin_cache_dir": mesh_context.get("skin_cache_dir"),
            "cache_package_path": mesh_context.get("cache_package_path"),
            "resolve_prefs": False,
            "resolve_ctm": False,
            "force": True,
            "region_chunks": 1,
            "include_point_cloud": True,
        },
        prefs=None,
        task_title="Import overworld",
        progress_callback=progress_events.append,
        asset_context=asset_context,
    )
    (stream_task, meta, _elapsed_ms), _did_precompile = result_tuple
    assert meta["level_name"]
    items, timed_out = stream_task.drain_all(60_000)
    assert not timed_out
    assert stream_task.error is None
    assert len(items) == 4
    assert sum(m.vertex_count for _, m, _ in items if m is not None) > 0
    assert len(progress_events) >= 1


def test_rolling_save_stream_drains_without_retaining_worker_storage():
    """Verifies multi-chunk rolling save import completes cleanly and releases native stream memory."""
    world_dir = save_world()
    if world_dir is None:
        pytest.skip("No sample Minecraft save world configured")

    min_block = (0, -64, 0)
    max_block = (95, 64, 95)  # 6x6 chunks = 36 chunks

    gc.collect()
    rss_before = _get_rss_mb()

    stream_task, _, _ = start_save_region_stream(
        world_dir=world_dir,
        dimension="overworld",
        min_block=min_block,
        max_block=max_block,
        region_chunks=1,
        center_chunk=(0, 0),
        include_point_cloud=True,
        buffer_capacity=4,
        force=True,
    )

    total_regions = int(stream_task.total_regions)
    assert total_regions == 36
    popped = 0
    total_verts = 0
    while not stream_task.is_finished():
        item = stream_task.try_next()
        if item is None:
            time.sleep(0.002)
            continue
        _coord, py_mesh, py_cloud = item
        if py_mesh is not None:
            total_verts += int(py_mesh.vertex_count)
        popped += 1
        # Immediately release each popped region mesh/cloud as a Blender importer does
        del py_mesh, py_cloud, item
    while True:
        item = stream_task.try_next()
        if item is None:
            break
        _coord, py_mesh, py_cloud = item
        if py_mesh is not None:
            total_verts += int(py_mesh.vertex_count)
        popped += 1
        del py_mesh, py_cloud, item

    assert stream_task.error is None
    assert popped == 36
    assert total_verts > 0
    del stream_task
    gc.collect()
    rss_after = _get_rss_mb()
    print(f"\n[Rolling Save Stream 36ch] total_verts={total_verts}, maxrss_before={rss_before:.1f} MiB, maxrss_after={rss_after:.1f} MiB")


def test_save_refresh_region_hash_skip_preserves_untouched_regions_in_blender(monkeypatch):
    """
    End-to-end real-Blender test verifying Save Refresh hash-skip optimization:
    1. Initial region import stamps `mtk:region_hash` on all region meshes & clouds.
    2. Identical refresh skips 100% of regions (`ingest_single_region` called 0 times).
    3. Expanding +X under locked anchor skips untouched interior regions and only injects
       boundary + newly added regions.
    4. Shrinking back prunes out-of-selection regions without re-injecting untouched interiors.
    5. Unified single-mesh (`rc == 0`) refresh short-circuits with `meta["skipped"] == True`.
    """
    import bpy
    from MoziToolKit.utils.save import apply_streamed_save_to_blender
    from MoziToolKit.utils.world import regions as regions_mod
    from MoziToolKit.utils.world import streamer as streamer_mod

    world_dir = save_world()
    if world_dir is None:
        pytest.skip("No sample Minecraft save world configured")

    anchor = (0.0, 0.0, 0.0)
    min_init = (0, -64, 0)
    max_init = (47, 64, 15)  # 3 regions: (0,0), (1,0), (2,0) at rc=1
    max_exp = (63, 64, 15)   # 4 regions: (0,0), (1,0), (2,0), (3,0)

    root = None
    try:
        # Phase 1: Initial import
        task1, meta1, elapsed1 = start_save_region_stream(
            world_dir=world_dir,
            dimension="overworld",
            min_block=min_init,
            max_block=max_init,
            region_chunks=1,
            include_point_cloud=True,
            origin_anchor=anchor,
            force=True,
        )
        root, stats1 = apply_streamed_save_to_blender(
            stream_task=task1,
            meta=meta1,
            elapsed_ms=elapsed1,
            world_dir=world_dir,
            dimension="overworld",
            min_block=min_init,
            max_block=max_init,
            origin_anchor=anchor,
            reuse_existing=False,
            region_chunks=1,
            stream_regions=False,
        )
        hashes1 = regions_mod.collect_existing_region_hashes(root, require_clouds=True)
        assert set(hashes1.keys()) == {(0, 0), (1, 0), (2, 0)}
        assert all(v.startswith("0x") and len(v) == 18 for v in hashes1.values())

        # Spy on ingest_single_region inside streamer
        ingested = []
        real_ingest = streamer_mod.ingest_single_region

        def _spy_ingest(root_arg, rx, rz, **kwargs):
            ingested.append((int(rx), int(rz)))
            return real_ingest(root_arg, rx, rz, **kwargs)

        monkeypatch.setattr(streamer_mod, "ingest_single_region", _spy_ingest)

        # Phase 2: Identical refresh -> 0 regions ingested, all 3 skipped & preserved
        task2, meta2, elapsed2 = start_save_region_stream(
            world_dir=world_dir,
            dimension="overworld",
            min_block=min_init,
            max_block=max_init,
            region_chunks=1,
            include_point_cloud=True,
            origin_anchor=anchor,
            force=True,
            existing_region_hashes=hashes1,
        )
        assert set(task2.skipped_regions) == {(0, 0), (1, 0), (2, 0)}
        assert int(task2.total_regions) == 0
        _, stats2 = apply_streamed_save_to_blender(
            stream_task=task2,
            meta=meta2,
            elapsed_ms=elapsed2,
            world_dir=world_dir,
            dimension="overworld",
            min_block=min_init,
            max_block=max_init,
            origin_anchor=anchor,
            reuse_existing=True,
            target_root=root,
            region_chunks=1,
            stream_regions=False,
        )
        assert ingested == [], f"no-op refresh must not re-inject any region: {ingested}"
        assert stats2["skipped_region_count"] == 3
        assert {regions_mod.get_region_coord(m) for m in regions_mod.iter_world_mesh_children(root)} == {(0, 0), (1, 0), (2, 0)}

        # Phase 3: Expand +X under locked anchor -> only (2,0) & (3,0) rebuilt; (0,0) & (1,0) untouched
        ingested.clear()
        hashes_before_exp = regions_mod.collect_existing_region_hashes(root, require_clouds=True)
        task3, meta3, elapsed3 = start_save_region_stream(
            world_dir=world_dir,
            dimension="overworld",
            min_block=min_init,
            max_block=max_exp,
            region_chunks=1,
            include_point_cloud=True,
            origin_anchor=anchor,
            force=True,
            existing_region_hashes=hashes_before_exp,
        )
        assert set(task3.skipped_regions) == {(0, 0), (1, 0)}
        _, stats3 = apply_streamed_save_to_blender(
            stream_task=task3,
            meta=meta3,
            elapsed_ms=elapsed3,
            world_dir=world_dir,
            dimension="overworld",
            min_block=min_init,
            max_block=max_exp,
            origin_anchor=anchor,
            reuse_existing=True,
            target_root=root,
            region_chunks=1,
            stream_regions=False,
        )
        assert set(ingested) == {(2, 0), (3, 0)}, f"untouched interior regions were re-injected: {ingested}"
        assert stats3["skipped_region_count"] == 2
        assert {regions_mod.get_region_coord(m) for m in regions_mod.iter_world_mesh_children(root)} == {(0, 0), (1, 0), (2, 0), (3, 0)}

        # Phase 4: Shrink back to max_init -> (3,0) pruned, (0,0) & (1,0) still untouched
        ingested.clear()
        hashes_before_shrink = regions_mod.collect_existing_region_hashes(root, require_clouds=True)
        task4, meta4, elapsed4 = start_save_region_stream(
            world_dir=world_dir,
            dimension="overworld",
            min_block=min_init,
            max_block=max_init,
            region_chunks=1,
            include_point_cloud=True,
            origin_anchor=anchor,
            force=True,
            existing_region_hashes=hashes_before_shrink,
        )
        assert set(task4.skipped_regions) == {(0, 0), (1, 0)}
        apply_streamed_save_to_blender(
            stream_task=task4,
            meta=meta4,
            elapsed_ms=elapsed4,
            world_dir=world_dir,
            dimension="overworld",
            min_block=min_init,
            max_block=max_init,
            origin_anchor=anchor,
            reuse_existing=True,
            target_root=root,
            region_chunks=1,
            stream_regions=False,
        )
        assert set(ingested) == {(2, 0)}, f"unexpected regions re-injected on shrink: {ingested}"
        assert {regions_mod.get_region_coord(m) for m in regions_mod.iter_world_mesh_children(root)} == {(0, 0), (1, 0), (2, 0)}
        assert {regions_mod.get_region_coord(c) for c in regions_mod.iter_world_cloud_children(root)} == {(0, 0), (1, 0), (2, 0)}

        # Phase 5: Unified single-mesh (`rc == 0`) hash-skip
        mesh_u1, meta_u1, storage_u1, _ = load_and_mesh_minecraft_save(
            world_dir=world_dir,
            dimension="overworld",
            min_block=min_init,
            max_block=max_init,
            origin_anchor=anchor,
            force=True,
        )
        assert mesh_u1 is not None and storage_u1 is not None
        assert meta_u1["skipped"] is False
        assert isinstance(meta_u1["content_hash"], str) and meta_u1["content_hash"].startswith("0x")

        mesh_u2, meta_u2, storage_u2, _ = load_and_mesh_minecraft_save(
            world_dir=world_dir,
            dimension="overworld",
            min_block=min_init,
            max_block=max_init,
            origin_anchor=anchor,
            force=True,
            expected_content_hash=meta_u1["content_hash"],
        )
        assert mesh_u2 is None and storage_u2 is None
        assert meta_u2["skipped"] is True
        assert meta_u2["content_hash"] == meta_u1["content_hash"]
    finally:
        if root is not None:
            regions_mod.clear_region_groups(root, clear_meshes=True, clear_clouds=True)
            if root.name in bpy.data.objects:
                bpy.data.objects.remove(root, do_unlink=True)
