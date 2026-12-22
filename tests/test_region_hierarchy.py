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
)
from MoziToolKit.utils.world.streamer import start_region_stream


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
    cfg = mtk.MesherConfig(origin_anchor=(0.0, 0.0, 0.0))
    world = mtk.VoxelWorld.from_storage(storage, config=cfg)
    assert world.rebuild_sections_only() == 2

    root = _make_root("TestRegionWorld")
    try:
        res = start_region_stream(
            root,
            world,
            region_chunks=4,
            sync_point_cloud=True,
            progressive=False,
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
    cfg = mtk.MesherConfig(origin_anchor=(0.0, 0.0, 0.0))
    world = mtk.VoxelWorld.from_storage(storage, config=cfg)
    world.rebuild_sections_only()

    root = _make_root("TestIncRegionWorld")
    session_key = "test_inc_region_session"
    _WORLD_SESSIONS[session_key] = world
    try:
        start_region_stream(
            root, world, region_chunks=4, sync_point_cloud=True, progressive=False, container_type="SYNC"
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

    import MoziToolKit.utils.world.regions as regions_mod
    from MoziToolKit.utils.world.assembler import VoxelWorldAssemblyRequest, assemble_voxel_world

    monkeypatch.setattr(regions_mod, "ensure_world_materials", lambda *a, **kw: None)

    storage = mtk.VoxelStorage()
    storage.set_block(0, 0, 0, "minecraft:stone")   # region (0, 0)
    storage.set_block(64, 0, 0, "minecraft:dirt")   # region (1, 0)
    cfg = mtk.MesherConfig(origin_anchor=(0.0, 0.0, 0.0))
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
        origin_anchor=(0.0, 0.0, 0.0),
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


def test_save_and_sync_multi_layer_container_ssot(monkeypatch):
    """Verifies SAVE and SYNC multi-layer containers resolve cleanly from any descendant."""
    mtk = get_libmtk()
    if mtk is None:
        pytest.skip("libmtk_py unavailable")

    import MoziToolKit.utils.world.regions as regions_mod
    from MoziToolKit.operators.save.utils import (
        is_save_child_object,
        is_save_root_container,
        resolve_save_container,
    )
    from MoziToolKit.utils.materials.biome.updater import is_mtk_object
    from MoziToolKit.utils.world.hierarchy import resolve_root_container
    from MoziToolKit.utils.world.sync_container import (
        is_yefira_child_object,
        is_yefira_root_object,
        resolve_world_root_object,
    )

    monkeypatch.setattr(regions_mod, "ensure_world_materials", lambda *a, **kw: None)

    storage = mtk.VoxelStorage()
    storage.set_block(0, 0, 0, "minecraft:stone")
    storage.set_block(64, 0, 0, "minecraft:dirt")
    world = mtk.VoxelWorld.from_storage(storage, config=mtk.MesherConfig(origin_anchor=(0.0, 0.0, 0.0)))
    world.rebuild_sections_only()

    save_root = _make_root("Save_MultiLayerTest")
    save_root["mozi_save_uuid"] = "test-save-uuid-123"
    sync_root = bpy.data.objects.new("Yefira_World_MultiLayerTest", None)
    sync_root["mtk:is_container"] = True
    sync_root["mtk:container_type"] = "SYNC"
    sync_root["mtk:is_yefira_world"] = True
    bpy.context.scene.collection.objects.link(sync_root)

    try:
        # 1. SAVE multi-layer hierarchy
        start_region_stream(
            save_root, world, region_chunks=4, sync_point_cloud=True, progressive=False, container_type="SAVE"
        )
        save_mg = find_group_empty(save_root, ROLE_MESH_GROUP)
        save_cg = find_group_empty(save_root, ROLE_CLOUD_GROUP)
        save_meshes = iter_world_mesh_children(save_root)
        save_clouds = iter_world_cloud_children(save_root)
        assert save_mg is not None and save_cg is not None
        assert len(save_meshes) == 2 and len(save_clouds) == 2

        assert is_save_root_container(save_root)
        assert not is_save_child_object(save_root)
        for child in (save_mg, save_cg, save_meshes[0], save_meshes[1], save_clouds[0], save_clouds[1]):
            assert not is_save_root_container(child)
            assert is_save_child_object(child)
            assert resolve_root_container(child) == save_root
            r, m, c = resolve_save_container(child)
            assert r == save_root
            assert m is not None
            assert c is not None
            assert is_mtk_object(child)

        # 2. SYNC multi-layer hierarchy (including Yefira_World_* sub-container name guard)
        start_region_stream(
            sync_root, world, region_chunks=4, sync_point_cloud=True, progressive=False, container_type="SYNC"
        )
        sync_mg = find_group_empty(sync_root, ROLE_MESH_GROUP)
        sync_cg = find_group_empty(sync_root, ROLE_CLOUD_GROUP)
        sync_meshes = iter_world_mesh_children(sync_root)
        sync_clouds = iter_world_cloud_children(sync_root)
        assert sync_mg is not None and sync_cg is not None

        assert is_yefira_root_object(sync_root)
        assert not is_yefira_root_object(sync_mg)
        assert not is_yefira_root_object(sync_cg)
        for child in (sync_mg, sync_cg, sync_meshes[0], sync_clouds[0]):
            assert is_yefira_child_object(child)
            assert resolve_world_root_object(child) == sync_root
            assert resolve_root_container(child) == sync_root
    finally:
        for r in (save_root, sync_root):
            clear_region_groups(r, clear_meshes=True, clear_clouds=True)
            if r.name in bpy.data.objects:
                bpy.data.objects.remove(r, do_unlink=True)


def test_point_cloud_ssot_region_mapping_and_visibility(monkeypatch):
    """Verifies point cloud SSOT resolves matching (rx, rz) pairs and batch visibility."""
    mtk = get_libmtk()
    if mtk is None:
        pytest.skip("libmtk_py unavailable")

    import MoziToolKit.utils.world.regions as regions_mod
    from MoziToolKit.utils.point_cloud import (
        are_world_clouds_visible,
        count_world_cloud_voxels,
        get_associated_parent_mesh,
        get_associated_voxel_cloud,
        resolve_world_point_clouds,
        set_world_clouds_visibility,
    )
    from MoziToolKit.utils.world.regions import get_region_coord

    monkeypatch.setattr(regions_mod, "ensure_world_materials", lambda *a, **kw: None)

    storage = mtk.VoxelStorage()
    storage.set_block(0, 0, 0, "minecraft:stone")   # region (0, 0)
    storage.set_block(64, 0, 0, "minecraft:dirt")   # region (1, 0)
    world = mtk.VoxelWorld.from_storage(storage, config=mtk.MesherConfig(origin_anchor=(0.0, 0.0, 0.0)))
    world.rebuild_sections_only()

    root = _make_root("TestPointCloudSSOT")
    try:
        start_region_stream(
            root, world, region_chunks=4, sync_point_cloud=True, progressive=False, container_type="SAVE"
        )
        meshes_by_coord = {get_region_coord(m): m for m in iter_world_mesh_children(root)}
        clouds_by_coord = {get_region_coord(c): c for c in iter_world_cloud_children(root)}
        assert set(meshes_by_coord.keys()) == {(0, 0), (1, 0)}
        assert set(clouds_by_coord.keys()) == {(0, 0), (1, 0)}

        # Selecting a specific region mesh resolves its exact matching region cloud
        for coord in ((0, 0), (1, 0)):
            r, pm, pc, all_c = resolve_world_point_clouds(meshes_by_coord[coord])
            assert r == root
            assert pm == meshes_by_coord[coord]
            assert pc == clouds_by_coord[coord]
            assert len(all_c) == 2
            assert get_associated_voxel_cloud(meshes_by_coord[coord]) == clouds_by_coord[coord]
            assert get_associated_parent_mesh(clouds_by_coord[coord]) == meshes_by_coord[coord]

        all_clouds = list(clouds_by_coord.values())
        assert count_world_cloud_voxels(all_clouds) == 2
        assert not are_world_clouds_visible(all_clouds)
        assert set_world_clouds_visibility(all_clouds, True) == 2
        assert are_world_clouds_visible(all_clouds)
        assert set_world_clouds_visibility(all_clouds, False) == 2
        assert not are_world_clouds_visible(all_clouds)
    finally:
        clear_region_groups(root, clear_meshes=True, clear_clouds=True)
        if root.name in bpy.data.objects:
            bpy.data.objects.remove(root, do_unlink=True)


def test_live_sync_pump_prunes_out_of_selection_regions_and_clouds(monkeypatch):
    """Verifies Live Sync pump prunes stale region meshes & point clouds on selection shrink/save switch."""
    mtk = get_libmtk()
    if mtk is None:
        pytest.skip("libmtk_py unavailable")

    import MoziToolKit.operators.sync.sync_pump as sync_pump
    import MoziToolKit.utils.world.regions as regions_mod
    from MoziToolKit.operators.sync.properties import set_active_sync_container
    from MoziToolKit.utils.world.regions import get_region_coord

    monkeypatch.setattr(regions_mod, "ensure_world_materials", lambda *a, **kw: None)

    def _build_world(blocks):
        s = mtk.VoxelStorage()
        for x, y, z, b in blocks:
            s.set_block(x, y, z, b)
        w = mtk.VoxelWorld.from_storage(s, config=mtk.MesherConfig(origin_anchor=(0.0, 0.0, 0.0)))
        w.rebuild_sections_only()
        return s, w

    s_large, w_large = _build_world([
        (0, 0, 0, "minecraft:stone"),     # region (0, 0)
        (64, 0, 0, "minecraft:dirt"),     # region (1, 0)
        (128, 0, 0, "minecraft:oak_log"), # region (2, 0)
    ])
    s_small, w_small = _build_world([
        (0, 0, 0, "minecraft:stone"),     # region (0, 0) only
    ])
    s_empty, w_empty = _build_world([])

    class _StubSyncSession:
        def __init__(self, storage, world, events_per_tick):
            self.storage = storage
            self.world = world
            self.events_per_tick = list(events_per_tick)
            self.is_active = True
            self.is_connected = True
            self.connection_status = "CONNECTED"
            self.current_url = "ipc://test"
            self.region_chunks = 4
            self.atlas = None
            self.manifest_fingerprint = None
            self.server_uuid = ""
            self.state_hash = 0

        def poll_events(self):
            return self.events_per_tick.pop(0) if self.events_per_tick else []

        def active_regions(self, rc):
            return self.world.active_regions(rc)

        def extract_region_point_cloud(self, rx, rz, rc):
            return self.world.extract_region_point_cloud(rx, rz, rc)

        def get_storage(self):
            return self.storage

    root = bpy.data.objects.new("Yefira_World_PruneTest", None)
    root["mtk:is_container"] = True
    root["mtk:container_type"] = "SYNC"
    root["mtk:is_yefira_world"] = True
    bpy.context.scene.collection.objects.link(root)
    set_active_sync_container(bpy.context.scene, root)

    active_session = [None]
    monkeypatch.setattr(
        sync_pump,
        "_get_pump_delegate",
        lambda name, default: (
            (lambda: active_session[0])
            if name == "get_sync_bridge_session"
            else ((lambda _scene: root) if name == "get_active_sync_container" else default)
        ),
    )

    try:
        sync_pump.stop_sync_timer()

        def _drain_sync_ticks(max_ticks: int = 64) -> None:
            pump = sync_pump._REGION_PUMP
            for _ in range(max_ticks):
                sync_pump._sync_timer_tick()
                session = active_session[0]
                has_events = bool(getattr(session, "events_per_tick", None))
                if not pump.mesh_queue and not pump.cloud_queue and not has_events:
                    return
            raise AssertionError(
                f"Sync pump did not drain within {max_ticks} ticks "
                f"(meshes={len(pump.mesh_queue)}, clouds={len(pump.cloud_queue)})"
            )

        # Phase 1: Large selection (3 regions)
        large_regions = {c: w_large.assemble_region(c[0], c[1], 4) for c in w_large.active_regions(4)}
        active_session[0] = _StubSyncSession(
            s_large,
            w_large,
            [
                [
                    {
                        "type": "REGION_MESHES_READY",
                        "region_chunks": 4,
                        "is_full_sync": True,
                        "generation": 1,
                        "regions": large_regions,
                    },
                    {"type": "STREAM_FINISHED", "built_sections": 3},
                ],
            ],
        )
        _drain_sync_ticks()
        assert {get_region_coord(m) for m in iter_world_mesh_children(root)} == {(0, 0), (1, 0), (2, 0)}
        assert {get_region_coord(c) for c in iter_world_cloud_children(root)} == {(0, 0), (1, 0), (2, 0)}

        # Phase 2: Shrink selection / switch to smaller save (1 region), with STREAM_FINISHED
        # arriving on a LATER tick after the region queue has already drained!
        small_regions = {c: w_small.assemble_region(c[0], c[1], 4) for c in w_small.active_regions(4)}
        active_session[0] = _StubSyncSession(
            s_small,
            w_small,
            [
                [
                    {
                        "type": "REGION_MESHES_READY",
                        "region_chunks": 4,
                        "is_full_sync": True,
                        "generation": 2,
                        "regions": small_regions,
                    },
                ],
                [
                    {"type": "STREAM_FINISHED", "built_sections": 1},
                ],
            ],
        )
        _drain_sync_ticks()
        assert {get_region_coord(m) for m in iter_world_mesh_children(root)} == {(0, 0)}
        assert {get_region_coord(c) for c in iter_world_cloud_children(root)} == {(0, 0)}

        # Phase 3: Shrink to empty selection (0 regions)
        active_session[0] = _StubSyncSession(
            s_empty,
            w_empty,
            [
                [
                    {
                        "type": "REGION_MESHES_READY",
                        "region_chunks": 4,
                        "is_full_sync": True,
                        "generation": 3,
                        "regions": {},
                    },
                    {"type": "STREAM_FINISHED", "built_sections": 0},
                ],
            ],
        )
        _drain_sync_ticks()
        assert iter_world_mesh_children(root) == []
        assert iter_world_cloud_children(root) == []
    finally:
        sync_pump.stop_sync_timer()
        set_active_sync_container(bpy.context.scene, None)
        clear_region_groups(root, clear_meshes=True, clear_clouds=True)
        if root.name in bpy.data.objects:
            bpy.data.objects.remove(root, do_unlink=True)


def test_live_sync_incremental_resize_preserves_untouched_region_meshes_and_clouds(monkeypatch):
    """
    Verifies that when Live Sync emits an incremental baseline update (`is_full_sync=False`)
    followed by `STREAM_FINISHED`, Blender updates ONLY the changed/added regions and prunes
    removed regions without re-injecting or re-extracting untouched interior region meshes
    or companion point clouds.
    """
    mtk = get_libmtk()
    if mtk is None:
        pytest.skip("libmtk_py unavailable")

    from MoziToolKit.operators.sync import sync_pump
    from MoziToolKit.operators.sync.properties import set_active_sync_container
    from MoziToolKit.utils.world import regions as regions_mod
    from MoziToolKit.utils.world.regions import get_region_coord

    monkeypatch.setattr(regions_mod, "ensure_world_materials", lambda *a, **kw: None)

    def _build_world(blocks):
        s = mtk.VoxelStorage()
        for x, y, z, b in blocks:
            s.set_block(x, y, z, b)
        w = mtk.VoxelWorld.from_storage(s, config=mtk.MesherConfig(origin_anchor=(0.0, 0.0, 0.0)))
        w.rebuild_sections_only()
        return s, w

    s_init, w_init = _build_world([
        (0, 0, 0, "minecraft:stone"),
        (64, 0, 0, "minecraft:dirt"),
        (128, 0, 0, "minecraft:oak_log"),
    ])
    s_exp, w_exp = _build_world([
        (0, 0, 0, "minecraft:stone"),
        (64, 0, 0, "minecraft:dirt"),
        (128, 0, 0, "minecraft:oak_log"),
        (192, 0, 0, "minecraft:cobblestone"),
    ])
    s_shrunk, w_shrunk = _build_world([
        (0, 0, 0, "minecraft:stone"),
        (64, 0, 0, "minecraft:dirt"),
        (128, 0, 0, "minecraft:oak_log"),
    ])

    extracted_clouds = []

    class _SpySyncSession:
        def __init__(self, storage, world, events_per_tick, rc=4):
            self.is_active = True
            self.is_connected = True
            self.connection_status = "CONNECTED"
            self.current_url = "ipc://test-incremental"
            self.atlas = None
            self.manifest_fingerprint = None
            self.region_chunks = rc
            self.server_uuid = "0123456789abcdef0123456789abcdef"
            self.state_hash = 0xCAFEBABE
            self.current_epoch = 1
            self.current_sequence = 1
            self._storage = storage
            self._world = world
            self.events_per_tick = list(events_per_tick)

        def poll_events(self):
            return self.events_per_tick.pop(0) if self.events_per_tick else []

        def active_regions(self, rc):
            return self._world.active_regions(rc)

        def extract_region_point_cloud(self, rx, rz, rc):
            extracted_clouds.append((int(rx), int(rz)))
            return self._world.extract_region_point_cloud(rx, rz, rc)

        def get_storage(self):
            return self._storage

        def resolved_origin_anchor(self):
            return (0.0, 0.0, 0.0)

        @property
        def origin_anchor(self):
            return (0.0, 0.0, 0.0)

    root = bpy.data.objects.new("Yefira_World_IncrementalTest", None)
    root["mtk:is_container"] = True
    root["mtk:container_type"] = "SYNC"
    root["mtk:is_yefira_world"] = True
    root["mtk:anchor_world"] = [0.0, 0.0, 0.0]
    bpy.context.scene.collection.objects.link(root)
    set_active_sync_container(bpy.context.scene, root)

    active_session = [None]
    monkeypatch.setattr(sync_pump, "get_sync_bridge_session", lambda: active_session[0])
    monkeypatch.setattr(sync_pump, "get_active_sync_container", lambda scene=None: root)
    monkeypatch.setattr(sync_pump, "_get_pump_delegate", lambda name, default: default)

    ingested_calls = []
    real_ingest = regions_mod.ingest_single_region

    def _spy_ingest(root_arg, rx, rz, **kwargs):
        ingested_calls.append((int(rx), int(rz), bool(kwargs.get("sync_mesh")), bool(kwargs.get("sync_point_cloud"))))
        return real_ingest(root_arg, rx, rz, **kwargs)

    monkeypatch.setattr(regions_mod, "ingest_single_region", _spy_ingest)

    try:
        sync_pump.stop_sync_timer()

        def _drain():
            pump = sync_pump._REGION_PUMP
            for _ in range(64):
                sync_pump._sync_timer_tick()
                session = active_session[0]
                if not pump.mesh_queue and not pump.cloud_queue and not getattr(session, "events_per_tick", None):
                    return
            raise AssertionError("Sync pump did not drain")

        # Phase 1: Full initial baseline with 3 regions
        init_regions = {c: w_init.assemble_region(c[0], c[1], 4) for c in w_init.active_regions(4)}
        active_session[0] = _SpySyncSession(
            s_init,
            w_init,
            [[
                {
                    "type": "REGION_MESHES_READY",
                    "region_chunks": 4,
                    "is_full_sync": True,
                    "generation": 1,
                    "regions": init_regions,
                },
                {"type": "STREAM_FINISHED", "built_sections": 3},
            ]],
        )
        _drain()
        assert {get_region_coord(m) for m in iter_world_mesh_children(root)} == {(0, 0), (1, 0), (2, 0)}
        assert {get_region_coord(c) for c in iter_world_cloud_children(root)} == {(0, 0), (1, 0), (2, 0)}

        # Phase 2: Incremental expansion — Rust only emits changed (2,0) & new (3,0) with is_full_sync=False
        ingested_calls.clear()
        extracted_clouds.clear()
        exp_delta = {
            (2, 0): w_exp.assemble_region(2, 0, 4),
            (3, 0): w_exp.assemble_region(3, 0, 4),
        }
        active_session[0] = _SpySyncSession(
            s_exp,
            w_exp,
            [[
                {
                    "type": "REGION_MESHES_READY",
                    "region_chunks": 4,
                    "is_full_sync": False,
                    "generation": 2,
                    "regions": exp_delta,
                },
                {"type": "STREAM_FINISHED", "built_sections": 4},
            ]],
        )
        _drain()

        assert {get_region_coord(m) for m in iter_world_mesh_children(root)} == {(0, 0), (1, 0), (2, 0), (3, 0)}
        assert {get_region_coord(c) for c in iter_world_cloud_children(root)} == {(0, 0), (1, 0), (2, 0), (3, 0)}
        touched_meshes = {(rx, rz) for (rx, rz, sm, _) in ingested_calls if sm}
        touched_clouds = {(rx, rz) for (rx, rz, _, sc) in ingested_calls if sc}
        assert touched_meshes == {(2, 0), (3, 0)}, f"untouched meshes were re-injected: {touched_meshes}"
        assert touched_clouds == {(2, 0), (3, 0)}, f"untouched clouds were re-injected: {touched_clouds}"
        assert set(extracted_clouds) == {(2, 0), (3, 0)}, f"untouched clouds were re-extracted: {extracted_clouds}"

        # Phase 3: Incremental shrink — Rust emits (3,0): None and boundary (2,0) with is_full_sync=False
        ingested_calls.clear()
        extracted_clouds.clear()
        shrink_delta = {
            (2, 0): w_shrunk.assemble_region(2, 0, 4),
            (3, 0): None,
        }
        active_session[0] = _SpySyncSession(
            s_shrunk,
            w_shrunk,
            [[
                {
                    "type": "REGION_MESHES_READY",
                    "region_chunks": 4,
                    "is_full_sync": False,
                    "generation": 3,
                    "regions": shrink_delta,
                },
                {"type": "STREAM_FINISHED", "built_sections": 3},
            ]],
        )
        _drain()

        assert {get_region_coord(m) for m in iter_world_mesh_children(root)} == {(0, 0), (1, 0), (2, 0)}
        assert {get_region_coord(c) for c in iter_world_cloud_children(root)} == {(0, 0), (1, 0), (2, 0)}
        touched_meshes = {(rx, rz) for (rx, rz, sm, _) in ingested_calls if sm}
        touched_clouds = {(rx, rz) for (rx, rz, _, sc) in ingested_calls if sc}
        assert touched_meshes == {(2, 0), (3, 0)}, f"untouched meshes touched on shrink: {touched_meshes}"
        assert touched_clouds == {(2, 0)}, f"untouched clouds touched on shrink: {touched_clouds}"
        assert set(extracted_clouds) == {(2, 0)}, f"untouched clouds extracted on shrink: {extracted_clouds}"
    finally:
        sync_pump.stop_sync_timer()
        set_active_sync_container(bpy.context.scene, None)
        clear_region_groups(root, clear_meshes=True, clear_clouds=True)
        if root.name in bpy.data.objects:
            bpy.data.objects.remove(root, do_unlink=True)


def test_standalone_meshing_options_ssot_across_save_scene_and_sync():
    """Verifies mozi_meshing SSOT and standalone panel work identically for SAVE, SCENE, and SYNC."""
    from MoziToolKit.operators.mesh.meshing_props import (
        ensure_object_meshing_props_initialized,
        sync_object_meshing_props,
    )
    from MoziToolKit.operators.mesh.rebuild_context import resolve_rebuild_flags
    from MoziToolKit.ui.panel_meshing import _resolve_meshing_target

    roots = []
    try:
        for ctype, name in (("SAVE", "Save_MeshOptTest"), ("SCENE", "[Scene] MeshOptTest"), ("SYNC", "Yefira_World_MeshOptTest")):
            root = bpy.data.objects.new(name, None)
            root["mtk:is_container"] = True
            root["mtk:container_type"] = ctype
            bpy.context.scene.collection.objects.link(root)
            roots.append(root)

            target, _, resolved_type = _resolve_meshing_target(root)
            assert target == root
            assert resolved_type == ctype

            props = ensure_object_meshing_props_initialized(root)
            assert props is not None and props.is_initialized
            assert not props.is_dirty

            # Editing mozi_meshing marks dirty, persists to mtk_* custom props, and drives rebuild flags
            props.enable_greedy_meshing = True
            props.region_chunks = "2"
            assert props.is_dirty
            assert root.get("mtk_enable_greedy_meshing") is True
            assert root.get("mtk_region_chunks") == "2"

            flags = resolve_rebuild_flags(object(), root, None, None)
            assert flags["enable_greedy_meshing"] is True
            assert flags["region_chunks"] == "2"

            # Syncing after rebuild clears dirty flag
            sync_object_meshing_props(root, flags, clear_dirty=True)
            assert not props.is_dirty
    finally:
        for r in roots:
            if r.name in bpy.data.objects:
                bpy.data.objects.remove(r, do_unlink=True)


def test_meshing_panels_are_read_only_in_draw_and_registered_in_properties():
    """Verifies N-panel & Properties object/data panels exist and never mutate IDs inside draw()."""
    from types import SimpleNamespace
    from MoziToolKit.ui.panel_meshing import (
        MOZI_PT_container_meshing_options_data,
        MOZI_PT_object_meshing_options,
        MOZI_PT_view3d_meshing_options,
        _draw_meshing_panel_content,
    )

    class _DummyLayout:
        def __init__(self):
            self.props = []
            self.labels = []
            self.operators = []
            self.scale_y = 1.0
            self.alert = False
            self.use_property_split = False
            self.use_property_decorate = True

        def box(self):
            return self

        def row(self, align=False):
            return self

        def column(self, align=False):
            return self

        def label(self, text="", icon="NONE"):
            self.labels.append(text)

        def prop(self, data, prop_name, text=""):
            self.props.append(prop_name)

        def context_pointer_set(self, name, data):
            pass

        def operator(self, idname, text="", icon="NONE"):
            op = SimpleNamespace(target_container="")
            self.operators.append(idname)
            return op

    root = bpy.data.objects.new("Save_PanelDrawReadOnlyTest", None)
    root["mtk:is_container"] = True
    root["mtk:container_type"] = "SAVE"
    bpy.context.scene.collection.objects.link(root)

    mesh_data = bpy.data.meshes.new("Save_PanelDrawReadOnlyChild")
    child = bpy.data.objects.new("Save_PanelDrawReadOnlyChild", mesh_data)
    child.parent = root
    bpy.context.scene.collection.objects.link(child)
    try:
        # Both N-panel and Properties panels poll True for root Empty
        ctx_root = SimpleNamespace(object=root, active_object=root)
        assert MOZI_PT_view3d_meshing_options.poll(ctx_root) is True
        assert MOZI_PT_object_meshing_options.poll(ctx_root) is True
        assert MOZI_PT_container_meshing_options_data.poll(ctx_root) is True

        # Child mesh shows in N-panel and Object Properties, NOT Empty Data Properties
        ctx_child = SimpleNamespace(object=child, active_object=child)
        assert MOZI_PT_view3d_meshing_options.poll(ctx_child) is True
        assert MOZI_PT_object_meshing_options.poll(ctx_child) is True
        assert MOZI_PT_container_meshing_options_data.poll(ctx_child) is False

        # CRITICAL: draw() on an uninitialized object MUST NOT mutate is_initialized synchronously
        assert root.mozi_meshing.is_initialized is False
        layout = _DummyLayout()
        _draw_meshing_panel_content(layout, ctx_root)
        assert root.mozi_meshing.is_initialized is False, "Panel.draw() must never write ID properties!"
        assert "region_chunks" in layout.props
        assert "enable_ao" in layout.props
        assert "mozi.rebuild_mesh" in layout.operators
    finally:
        for o in (child, root):
            if o.name in bpy.data.objects:
                bpy.data.objects.remove(o, do_unlink=True)
        if mesh_data.name in bpy.data.meshes:
            bpy.data.meshes.remove(mesh_data)


def test_incremental_region_rebuild_bails_on_config_mismatch_and_rebalances_cross_boundary():
    """Verifies matches_config guard and cross-boundary companion cloud rebalancing."""
    import libmtk_py
    from MoziToolKit.bridge.world.session import _WORLD_SESSIONS
    from MoziToolKit.utils.point_cloud.dirty_tracker import mark_cloud_dirty
    from MoziToolKit.utils.world.regions import (
        clear_region_groups,
        get_region_coord,
        iter_world_cloud_children,
        try_incremental_region_cloud_rebuild,
    )

    storage = libmtk_py.VoxelStorage()
    storage.set_block(15, 0, 0, "minecraft:stone")  # region (0, 0) with rc=1
    storage.set_block(16, 0, 0, "minecraft:dirt")   # region (1, 0) with rc=1
    cfg = libmtk_py.MesherConfig(coordinate_system="z_up", origin_anchor=(0.0, 0.0, 0.0), enable_ao=True)
    world = libmtk_py.VoxelWorld.from_storage(storage, config=cfg)
    world.rebuild_sections_only()

    root = bpy.data.objects.new("Save_IncRebalanceTest", None)
    root["mtk:is_container"] = True
    root["mtk:container_type"] = "SAVE"
    bpy.context.scene.collection.objects.link(root)
    session_key = "test_inc_rebalance_session"
    _WORLD_SESSIONS[session_key] = world
    try:
        start_region_stream(root, world, region_chunks=1, sync_point_cloud=True, progressive=False)
        clouds_by_coord = {get_region_coord(c): c for c in iter_world_cloud_children(root)}
        assert set(clouds_by_coord.keys()) == {(0, 0), (1, 0)}

        # Mark region (0, 0) cloud dirty
        mark_cloud_dirty(clouds_by_coord[(0, 0)])

        # 1. Config mismatch (enable_ao=False vs True) MUST bail out (return None)
        mismatched_cfg = libmtk_py.MesherConfig(
            coordinate_system="z_up",
            origin_anchor=(0.0, 0.0, 0.0),
            enable_ao=False,
        )
        res_mismatch = try_incremental_region_cloud_rebuild(
            root,
            session_key,
            region_chunks=1,
            expected_config=mismatched_cfg,
        )
        assert res_mismatch is None

        # 2. Config mismatch (enable_ctm=True vs world with ctm_solver=None) MUST bail out
        res_ctm_mismatch = try_incremental_region_cloud_rebuild(
            root,
            session_key,
            region_chunks=1,
            expected_config=cfg,
            expected_enable_ctm=True,
        )
        assert res_ctm_mismatch is None

        # 3. Matching config + enable_ctm=False succeeds cleanly
        res_match = try_incremental_region_cloud_rebuild(
            root,
            session_key,
            region_chunks=1,
            expected_config=cfg,
            expected_enable_ctm=False,
        )
        assert res_match is not None
        assert res_match["dirty_clouds_count"] == 1
    finally:
        _WORLD_SESSIONS.pop(session_key, None)
        clear_region_groups(root, clear_meshes=True, clear_clouds=True)
        if root.name in bpy.data.objects:
            bpy.data.objects.remove(root, do_unlink=True)
