"""End-to-end Blender tests for Phase 2 dual sub-container Region hierarchy and mode switching."""

from __future__ import annotations

import bpy
import pytest

from MoziToolKit.bridge.engine import get_libmtk
from MoziToolKit.operators.mesh.rebuild_targets import resolve_mesh_rebuild_targets
from MoziToolKit.utils.world.hierarchy import is_mtk_container, resolve_hierarchy
from MoziToolKit.utils.world.regions import (
    ROLE_CLOUD_GROUP,
    ROLE_MESH_GROUP,
    clear_region_groups,
    extract_merged_storage_from_root,
    find_group_empty,
    iter_world_cloud_children,
    iter_world_mesh_children,
    sync_regions_to_blender,
)


def _make_root(name: str) -> bpy.types.Object:
    root = bpy.data.objects.new(name, None)
    root["mtk:is_container"] = True
    root["mtk:container_type"] = "SAVE"
    bpy.context.scene.collection.objects.link(root)
    return root


def test_region_hierarchy_sync_resolution_and_cloud_merge(monkeypatch):
    mtk = get_libmtk()
    if mtk is None:
        pytest.skip("libmtk_py unavailable")

    # Stub ensure_world_materials so the test doesn't require a precompiled asset cache on disk
    import MoziToolKit.utils.world.regions as regions_mod
    monkeypatch.setattr(regions_mod, "ensure_world_materials", lambda *a, **kw: None)

    storage = mtk.VoxelStorage()
    storage.set_block(0, 0, 0, "minecraft:stone")   # region (0, 0)
    storage.set_block(64, 0, 0, "minecraft:dirt")   # region (1, 0)
    cfg = mtk.MesherConfig(origin_centered=False)
    world = mtk.VoxelWorld.from_storage(storage, config=cfg)
    assert world.rebuild_sections_only() == 2

    root = _make_root("TestRegionWorld")
    try:
        res = sync_regions_to_blender(
            root,
            world,
            region_chunks=4,
            sync_point_cloud=True,
            container_type="SAVE",
        )
        assert res["region_count"] == 2
        assert res["face_count"] == 12

        mesh_group = find_group_empty(root, ROLE_MESH_GROUP)
        cloud_group = find_group_empty(root, ROLE_CLOUD_GROUP)
        assert mesh_group is not None
        assert cloud_group is not None
        assert not is_mtk_container(mesh_group)
        assert not is_mtk_container(cloud_group)

        meshes = iter_world_mesh_children(root)
        clouds = iter_world_cloud_children(root)
        assert len(meshes) == 2
        assert len(clouds) == 2

        # Every node in the tree resolves back to the same Root Container!
        for target in (root, mesh_group, cloud_group, meshes[0], clouds[0]):
            hctx = resolve_hierarchy(target)
            assert hctx.root == root
            assert len(hctx.child_meshes) == 2
            assert hctx.point_cloud is not None
            assert hctx.has_voxel_data

        # extract_merged_storage_from_root merges both region clouds back into 1 storage in Rust
        merged_storage = extract_merged_storage_from_root(root)
        assert merged_storage is not None
        merged_cloud = merged_storage.to_point_cloud()
        assert len(merged_cloud) == 2

        # Switching to Unified clears dual sub-containers cleanly
        clear_region_groups(root, clear_meshes=True, clear_clouds=True)
        assert find_group_empty(root, ROLE_MESH_GROUP) is None
        assert find_group_empty(root, ROLE_CLOUD_GROUP) is None
        assert iter_world_mesh_children(root) == []
        assert iter_world_cloud_children(root) == []
    finally:
        clear_region_groups(root, clear_meshes=True, clear_clouds=True)
        if root.name in bpy.data.objects:
            bpy.data.objects.remove(root, do_unlink=True)


def test_incremental_region_delta_and_dirty_cloud_rebuild(monkeypatch):
    mtk = get_libmtk()
    if mtk is None:
        pytest.skip("libmtk_py unavailable")

    import MoziToolKit.utils.world.regions as regions_mod
    from MoziToolKit.bridge.world.session import _WORLD_SESSIONS
    from MoziToolKit.utils.point_cloud.dirty_tracker import (
        collect_dirty_region_clouds,
        is_cloud_dirty,
        mark_cloud_dirty,
    )
    from MoziToolKit.utils.world.regions import (
        apply_region_meshes_delta,
        get_region_coord,
        try_incremental_region_cloud_rebuild,
    )

    monkeypatch.setattr(regions_mod, "ensure_world_materials", lambda *a, **kw: None)

    storage = mtk.VoxelStorage()
    storage.set_block(0, 0, 0, "minecraft:stone")   # region (0, 0)
    storage.set_block(64, 0, 0, "minecraft:dirt")   # region (1, 0)
    cfg = mtk.MesherConfig(origin_centered=False)
    world = mtk.VoxelWorld.from_storage(storage, config=cfg)
    world.rebuild_sections_only()

    root = _make_root("TestIncRegionWorld")
    session_key = "test_inc_region_session"
    _WORLD_SESSIONS[session_key] = world
    try:
        sync_regions_to_blender(
            root, world, region_chunks=4, sync_point_cloud=True, container_type="SYNC"
        )
        clouds = iter_world_cloud_children(root)
        assert len(clouds) == 2
        # Plugin injection must leave all clouds clean!
        assert all(not is_cloud_dirty(c) for c in clouds)
        assert collect_dirty_region_clouds(root) == []

        # 1. Live Sync 1-region delta: remove region (1, 0), leave region (0, 0) untouched
        delta_res = apply_region_meshes_delta(
            root, {(1, 0): None}, 4, is_full_sync=False, container_type="SYNC"
        )
        assert delta_res["region_count"] == 1
        remaining = iter_world_mesh_children(root)
        assert len(remaining) == 1
        assert get_region_coord(remaining[0]) == (0, 0)

        # 2. Mark region (1, 0) cloud dirty and run incremental dirty-cloud rebuild
        c_r1 = next(c for c in clouds if get_region_coord(c) == (1, 0))
        mark_cloud_dirty(c_r1)
        assert is_cloud_dirty(c_r1)
        inc_res = try_incremental_region_cloud_rebuild(
            root, session_key, 4, container_type="SAVE"
        )
        assert inc_res is not None
        assert inc_res["dirty_clouds_count"] == 1
        assert not is_cloud_dirty(c_r1)
    finally:
        _WORLD_SESSIONS.pop(session_key, None)
        clear_region_groups(root, clear_meshes=True, clear_clouds=True)
        if root.name in bpy.data.objects:
            bpy.data.objects.remove(root, do_unlink=True)


def test_ssot_assembler_region_stream_end_to_end(monkeypatch):
    mtk = get_libmtk()
    if mtk is None:
        pytest.skip("libmtk_py unavailable")

    import MoziToolKit.utils.world.streamer as streamer_mod
    from MoziToolKit.utils.world.assembler import VoxelWorldAssemblyRequest, assemble_voxel_world

    monkeypatch.setattr(streamer_mod, "ensure_world_materials", lambda *a, **kw: None)

    storage = mtk.VoxelStorage()
    storage.set_block(0, 0, 0, "minecraft:stone")   # region (0, 0)
    storage.set_block(64, 0, 0, "minecraft:dirt")   # region (1, 0)
    cfg = mtk.MesherConfig(origin_centered=False)
    world = mtk.VoxelWorld.from_storage(storage, config=cfg)
    world.rebuild_sections_only()

    req = VoxelWorldAssemblyRequest(
        container_type="SAVE",
        root_name="TestSSOTStreamWorld",
        mesh_data=None,
        storage=storage,
        voxel_world=world,
        region_chunks=4,
        stream_regions=False,
        sync_point_cloud=True,
        origin_centered=False,
        reuse_existing=False,
    )
    res = assemble_voxel_world(req)
    root = res["root_obj"]
    try:
        assert root is not None
        assert res["region_count"] == 2
        assert res["face_count"] == 12
        assert len(iter_world_mesh_children(root)) == 2
        assert len(iter_world_cloud_children(root)) == 2
        assert root.get("mtk_region_chunks") == "4"

        # 0ms Instant Reconnect parity: merged multi-region cloud hash MUST match full storage hash!
        from MoziToolKit.utils.world.regions import extract_world_point_cloud
        from MoziToolKit.utils.mesh.ownership import find_voxel_cloud
        from MoziToolKit.utils.point_cloud import get_associated_voxel_cloud

        assert find_voxel_cloud(root) is not None
        assert get_associated_voxel_cloud(root) is not None
        merged_pc = extract_world_point_cloud(root)
        assert merged_pc is not None and len(merged_pc) == 2
        orig_pc = storage.to_point_cloud()
        assert merged_pc.compute_sparse_state_hash((0, 0, 0), (65, 1, 1), "minecraft:overworld") == (
            orig_pc.compute_sparse_state_hash((0, 0, 0), (65, 1, 1), "minecraft:overworld")
        )
    finally:
        clear_region_groups(root, clear_meshes=True, clear_clouds=True)
        if root.name in bpy.data.objects:
            bpy.data.objects.remove(root, do_unlink=True)
