"""Real Blender host tests for the MoziToolKit 3D Save Selector bridge & UI hooks."""

from __future__ import annotations

import bpy

from MoziToolKit.bridge.gui import (
    extract_blender_theme_snapshot,
    resolve_gui_binary,
    resolve_gui_translation_file,
)


def test_extract_blender_theme_snapshot_from_real_blender_context():
    snap = extract_blender_theme_snapshot(context=bpy.context)
    assert "theme" in snap
    assert isinstance(snap["ui_scale"], float) and snap["ui_scale"] > 0.0
    assert isinstance(snap["language"], str) and len(snap["language"]) > 0
    theme = snap["theme"]
    for key in (
        "is_dark",
        "viewport_bg_high",
        "viewport_bg_low",
        "grid",
        "selection_outline",
        "selection_active",
        "axis_x",
        "axis_y",
        "axis_z",
        "panel_bg",
        "panel_header",
        "topbar_bg",
        "statusbar_bg",
        "window_bg",
        "input_bg",
        "panel_outline",
        "widget_bg",
        "widget_bg_active",
        "widget_outline",
        "text",
        "text_active",
        "accent",
        "error",
        "warning",
    ):
        assert key in theme
        if key != "is_dark":
            assert len(theme[key]) == 4


def test_selector_operators_and_preference_registered():
    assert hasattr(bpy.ops.mozi, "open_save_selector")
    assert hasattr(bpy.ops.mozi, "import_minecraft_save")
    op_rna = bpy.ops.mozi.import_minecraft_save.get_rna_type()
    assert "use_selector_ui" in op_rna.properties
    assert op_rna.properties["use_selector_ui"].default is True

    from MoziToolKit.ui.preferences import MOZI_AddonPreferences

    assert "use_3d_selector_ui" in MOZI_AddonPreferences.__annotations__


def test_resolve_gui_binary_finds_built_binary():
    from MoziToolKit.bridge.engine import REQUIRED_GUI_API_VERSION, get_libmtk_gui

    gui = get_libmtk_gui()
    assert gui is not None
    assert gui.api_version() == REQUIRED_GUI_API_VERSION
    res = resolve_gui_binary()
    assert res is not None
    assert res.is_file()
    assert res.name.startswith("mtk-gui")


def test_resolve_gui_translation_file_maps_blender_locales():
    import json

    en_path = resolve_gui_translation_file("selector", "en_US")
    zh_hans = resolve_gui_translation_file("selector", "zh_HANS")
    zh_cn = resolve_gui_translation_file("selector", "zh_CN")
    assert en_path is not None and en_path.name == "en_US.json"
    assert zh_hans is not None and zh_hans.name == "zh_HANS.json"
    assert zh_cn == zh_hans
    assert resolve_gui_translation_file("selector", "xx_UNKNOWN") is None

    en_data = json.loads(en_path.read_text(encoding="utf-8"))
    zh_data = json.loads(zh_hans.read_text(encoding="utf-8"))
    en_keys = {k for k in en_data if not k.startswith("_")}
    zh_keys = {k for k in zh_data if not k.startswith("_")}
    assert en_keys == zh_keys and len(en_keys) >= 50


def test_collect_world_save_targets_filters_same_world_and_tracks_renames(tmp_path, monkeypatch):
    from MoziToolKit.operators.save.utils import (
        collect_world_save_targets,
        find_save_container_by_uuid,
    )
    from MoziToolKit.utils.system import save_registry as sr_mod

    monkeypatch.setenv("MOZI_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setattr(sr_mod, "_GLOBAL_REGISTRY", None)
    reg = sr_mod.get_save_registry()

    world_a = tmp_path / "world_a"
    world_b = tmp_path / "world_b"
    world_a.mkdir()
    world_b.mkdir()

    uid_a = "test-sel-uuid-a"
    uid_b = "test-sel-uuid-b"
    reg.register_save(world_a, save_uuid=uid_a)
    reg.register_save(world_b, save_uuid=uid_b)

    obj_a = bpy.data.objects.new("Castle_A", None)
    obj_a["mtk:is_container"] = True
    obj_a["mtk:container_type"] = "SAVE"
    obj_a["mtk:container_id"] = uid_a
    obj_a["mozi_save_uuid"] = uid_a
    obj_a["mtk_dimension"] = "overworld"
    obj_a["mtk_min_coord"] = [0, 60, 0]
    obj_a["mtk_max_coord"] = [15, 75, 15]
    obj_a["mtk_region_chunks"] = "2"
    obj_a["mtk_enable_ctm"] = False
    obj_a["mtk_weld_mode"] = "per_vertex"
    bpy.context.collection.objects.link(obj_a)

    obj_b = bpy.data.objects.new("Other_World_B", None)
    obj_b["mtk:is_container"] = True
    obj_b["mtk:container_type"] = "SAVE"
    obj_b["mtk:container_id"] = uid_b
    obj_b["mozi_save_uuid"] = uid_b
    bpy.context.collection.objects.link(obj_b)

    try:
        targets = collect_world_save_targets(world_a)
        assert len(targets) == 1
        assert targets[0]["id"] == uid_a
        assert targets[0]["name"] == "Castle_A"
        assert targets[0]["min"] == [0, 60, 0]
        assert targets[0]["max"] == [15, 75, 15]
        assert targets[0]["meshing_options"]["region_chunks"] == 2
        assert targets[0]["meshing_options"]["enable_ctm"] is False
        assert targets[0]["meshing_options"]["weld_mode"] == "per_vertex"

        # Renaming the Blender object preserves UUID lookup and updates target display name.
        obj_a.name = "Castle_Renamed"
        assert find_save_container_by_uuid(uid_a) == obj_a
        targets_after = collect_world_save_targets(world_a)
        assert targets_after[0]["name"] == "Castle_Renamed"
    finally:
        bpy.data.objects.remove(obj_a, do_unlink=True)
        bpy.data.objects.remove(obj_b, do_unlink=True)


def test_selector_apply_handler_syncs_per_container_meshing_options(tmp_path, monkeypatch):
    from MoziToolKit.operators.save import op_refresh_save
    from MoziToolKit.operators.save.utils import build_save_selector_apply_handler
    from MoziToolKit.utils.system import save_registry as sr_mod

    monkeypatch.setenv("MOZI_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setattr(sr_mod, "_GLOBAL_REGISTRY", None)
    reg = sr_mod.get_save_registry()

    world_dir = tmp_path / "world_apply"
    world_dir.mkdir()
    uid = "test-sel-apply-uuid"
    reg.register_save(world_dir, save_uuid=uid)

    obj = bpy.data.objects.new("Apply_Target", None)
    obj["mtk:is_container"] = True
    obj["mtk:container_type"] = "SAVE"
    obj["mtk:container_id"] = uid
    obj["mozi_save_uuid"] = uid
    obj["mtk_dimension"] = "overworld"
    obj["mtk_min_coord"] = [0, 60, 0]
    obj["mtk_max_coord"] = [15, 75, 15]
    bpy.context.collection.objects.link(obj)

    refreshed = []

    def _capture_refresh(_self, context):
        refreshed.append(context.view_layer.objects.active.name)
        return {"FINISHED"}

    monkeypatch.setattr(op_refresh_save.MOZI_OT_refresh_save_mesh, "execute", _capture_refresh)

    try:
        handler = build_save_selector_apply_handler(world_dir=world_dir)
        status = handler(
            uid,
            "the_nether",
            (-16, 32, -16),
            (32, 80, 32),
            {
                "weld_mode": "per_vertex",
                "region_chunks": 8,
                "enable_ao": False,
                "mesh_fluids": False,
                "origin_mode": "manual",
                "origin_anchor": [10.0, 64.0, -5.0],
                "enable_ctm": False,
                "enable_animated_textures": False,
                "smooth_biome_blend": False,
                "enable_greedy_meshing": False,
            },
            False,
        )
        assert "Apply_Target" in status
        assert refreshed == ["Apply_Target"]
        assert obj["mtk_dimension"] == "the_nether"
        assert list(obj["mtk_min_coord"]) == [-16, 32, -16]
        assert list(obj["mtk_max_coord"]) == [32, 80, 32]
        assert obj["mtk_weld_mode"] == "per_vertex"
        assert obj["mtk_region_chunks"] == "8"
        assert bool(obj["mtk_enable_ao"]) is False
        assert bool(obj["mtk_enable_ctm"]) is False
        assert obj.mozi_meshing.weld_mode == "per_vertex"
        assert obj.mozi_meshing.region_chunks == "8"
        assert obj.mozi_meshing.enable_ao is False
        assert obj.mozi_meshing.smooth_biome_blend is False
    finally:
        bpy.data.objects.remove(obj, do_unlink=True)


def test_selector_apply_cancelled_does_not_pollute_container(tmp_path, monkeypatch):
    from MoziToolKit.operators.save import op_refresh_save
    from MoziToolKit.operators.save.utils import build_save_selector_apply_handler
    from MoziToolKit.utils.system import save_registry as sr_mod

    monkeypatch.setenv("MOZI_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setattr(sr_mod, "_GLOBAL_REGISTRY", None)
    reg = sr_mod.get_save_registry()

    world_dir = tmp_path / "world_cancel"
    world_dir.mkdir()
    uid = "test-sel-cancel-uuid"
    reg.register_save(world_dir, save_uuid=uid)

    obj = bpy.data.objects.new("Cancel_Target", None)
    obj["mtk:is_container"] = True
    obj["mtk:container_type"] = "SAVE"
    obj["mtk:container_id"] = uid
    obj["mozi_save_uuid"] = uid
    obj["mtk_dimension"] = "overworld"
    obj["mtk_min_coord"] = [0, 60, 0]
    obj["mtk_max_coord"] = [15, 75, 15]
    obj["mtk_enable_ao"] = True
    bpy.context.collection.objects.link(obj)

    monkeypatch.setattr(
        op_refresh_save.MOZI_OT_refresh_save_mesh,
        "execute",
        lambda _self, _ctx: {"CANCELLED"},
    )

    try:
        handler = build_save_selector_apply_handler(world_dir=world_dir)
        status = handler(
            uid,
            "the_end",
            (-32, 0, -32),
            (32, 64, 32),
            {"enable_ao": False, "weld_mode": "none"},
            False,
        )
        assert "cancelled" in status.lower()
        assert obj["mtk_dimension"] == "overworld"
        assert list(obj["mtk_min_coord"]) == [0, 60, 0]
        assert list(obj["mtk_max_coord"]) == [15, 75, 15]
        assert bool(obj["mtk_enable_ao"]) is True
    finally:
        bpy.data.objects.remove(obj, do_unlink=True)


def test_collect_world_save_targets_deduplicates_cloned_uuids(tmp_path, monkeypatch):
    from MoziToolKit.operators.save.utils import collect_world_save_targets
    from MoziToolKit.utils.system import save_registry as sr_mod

    monkeypatch.setenv("MOZI_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setattr(sr_mod, "_GLOBAL_REGISTRY", None)
    reg = sr_mod.get_save_registry()

    world_dir = tmp_path / "world_dup"
    world_dir.mkdir()
    uid = "shared-dup-uuid"
    reg.register_save(world_dir, save_uuid=uid)

    orig = bpy.data.objects.new("Save_Dup", None)
    clone = bpy.data.objects.new("Save_Dup.001", None)
    for o in (orig, clone):
        o["mtk:is_container"] = True
        o["mtk:container_type"] = "SAVE"
        o["mtk:container_id"] = uid
        o["mozi_save_uuid"] = uid
        o["mtk_dimension"] = "overworld"
        o["mtk_min_coord"] = [0, 60, 0]
        o["mtk_max_coord"] = [15, 75, 15]
        bpy.context.collection.objects.link(o)

    try:
        targets = collect_world_save_targets(world_dir)
        assert len(targets) == 2
        ids = {t["id"] for t in targets}
        assert len(ids) == 2
        assert orig["mozi_save_uuid"] == uid
        assert clone["mozi_save_uuid"] != uid
        assert reg.get_world_dir(clone["mozi_save_uuid"]) == world_dir.resolve()
    finally:
        bpy.data.objects.remove(orig, do_unlink=True)
        bpy.data.objects.remove(clone, do_unlink=True)


def test_relink_rejects_invalid_folder_and_marks_dirty_on_valid(tmp_path, monkeypatch):
    import types
    from MoziToolKit.operators.save import op_relink_save
    from MoziToolKit.operators.save.properties import get_save_properties
    from MoziToolKit.utils.system import save_registry as sr_mod

    monkeypatch.setenv("MOZI_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setattr(sr_mod, "_GLOBAL_REGISTRY", None)
    reg = sr_mod.get_save_registry()

    old_world = tmp_path / "OldWorld"
    (old_world / "region").mkdir(parents=True)
    new_world = tmp_path / "NewWorld"
    (new_world / "region").mkdir(parents=True)
    (new_world / "level.dat").write_bytes(b"")
    bad_dir = tmp_path / "NotAWorld"
    bad_dir.mkdir()

    uid = "relink-test-uuid"
    reg.register_save(old_world, save_uuid=uid, level_name="OldWorld")

    obj = bpy.data.objects.new("Save_Relink_Obj", None)
    obj["mtk:is_container"] = True
    obj["mtk:container_type"] = "SAVE"
    obj["mtk:container_id"] = uid
    obj["mozi_save_uuid"] = uid
    obj["mtk_world_name"] = "OldWorld"
    bpy.context.collection.objects.link(obj)

    closed_worlds = []
    monkeypatch.setattr(
        op_relink_save,
        "close_selector_sessions_for_world",
        lambda p: closed_worlds.append(p) or 1,
    )

    try:
        ctx = types.SimpleNamespace(active_object=obj)

        # 1. Invalid folder must be rejected without touching registry
        bad_op = types.SimpleNamespace(
            directory=str(bad_dir),
            filepath="",
            target_uuid=uid,
            report=lambda *a: None,
        )
        res_bad = op_relink_save.MOZI_OT_relink_save_folder.execute(bad_op, ctx)
        assert res_bad == {"CANCELLED"}
        assert reg.get_world_dir(uid) == old_world.resolve()

        # 2. Selecting region/ subdir resolves to world root, updates metadata, marks dirty, closes old selector
        good_op = types.SimpleNamespace(
            directory=str(new_world / "region"),
            filepath="",
            target_uuid=uid,
            report=lambda *a: None,
        )
        res_good = op_relink_save.MOZI_OT_relink_save_folder.execute(good_op, ctx)
        assert res_good == {"FINISHED"}
        assert reg.get_world_dir(uid) == new_world.resolve()
        assert obj["mtk_world_name"] == "NewWorld"
        assert get_save_properties(obj, ensure_synced=False).is_dirty is True
        assert closed_worlds == [old_world.resolve()]
    finally:
        bpy.data.objects.remove(obj, do_unlink=True)


def test_panel_save_draw_read_only_and_single_selector_button(tmp_path, monkeypatch):
    import types
    from MoziToolKit.ui.panel_save import _draw_save_container_ui
    from MoziToolKit.utils.system import save_registry as sr_mod

    monkeypatch.setenv("MOZI_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setattr(sr_mod, "_GLOBAL_REGISTRY", None)
    reg = sr_mod.get_save_registry()

    world_dir = tmp_path / "world_ui"
    world_dir.mkdir()
    uid = "panel-ro-uuid"
    reg.register_save(world_dir, save_uuid=uid)

    obj = bpy.data.objects.new("Save_RO_Test", None)
    obj["mtk:is_container"] = True
    obj["mtk:container_type"] = "SAVE"
    obj["mtk:container_id"] = uid
    obj["mozi_save_uuid"] = uid
    obj["mtk_dimension"] = "overworld"
    obj["mtk_min_coord"] = [0, 0, 0]
    obj["mtk_max_coord"] = [15, 15, 15]
    obj.mozi_save.use_selector_ui = True
    obj.mozi_save.is_initialized = False
    bpy.context.collection.objects.link(obj)

    ops_drawn = []

    class _Layout:
        alert = False
        scale_y = 1.0
        def row(self, align=False): return self
        def column(self, align=False): return self
        def box(self): return self
        def separator(self): pass
        def label(self, text="", icon="NONE"): pass
        def prop(self, *a, **k): pass
        def operator(self, op_id, text="", icon="NONE"):
            ops_drawn.append(op_id)
            return types.SimpleNamespace()

    try:
        ctx = types.SimpleNamespace(active_object=obj)
        _draw_save_container_ui(_Layout(), ctx)
        # draw() must NOT have mutated is_initialized synchronously
        assert obj.mozi_save.is_initialized is False
        # Only one Open 3D Selector button should appear
        assert ops_drawn.count("mozi.open_save_selector") == 1
    finally:
        bpy.data.objects.remove(obj, do_unlink=True)


def test_collect_world_save_targets_includes_live_dirty_edits_and_anchor_preview(tmp_path, monkeypatch):
    from MoziToolKit.operators.mesh.meshing_props import ensure_object_meshing_props_initialized
    from MoziToolKit.operators.save.properties import get_save_properties
    from MoziToolKit.operators.save.utils import collect_world_save_targets
    from MoziToolKit.utils.system import save_registry as sr_mod

    monkeypatch.setenv("MOZI_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setattr(sr_mod, "_GLOBAL_REGISTRY", None)
    reg = sr_mod.get_save_registry()

    world_dir = tmp_path / "world_live_sync"
    world_dir.mkdir()
    uid = "live-sync-uuid-1"
    reg.register_save(world_dir, save_uuid=uid)

    obj = bpy.data.objects.new("LiveSync_Castle", None)
    obj["mtk:is_container"] = True
    obj["mtk:container_type"] = "SAVE"
    obj["mtk:container_id"] = uid
    obj["mozi_save_uuid"] = uid
    obj["mtk_dimension"] = "overworld"
    obj["mtk_min_coord"] = [0, 60, 0]
    obj["mtk_max_coord"] = [15, 75, 15]
    obj["mtk:anchor_world"] = [8.0, 60.0, 8.0]
    bpy.context.collection.objects.link(obj)

    anchor_state = getattr(bpy.context.scene, "mozi_anchor_edit", None)
    try:
        m_props = ensure_object_meshing_props_initialized(obj)
        assert m_props is not None
        m_props.weld_mode = "per_vertex"
        m_props.region_chunks = "8"
        m_props.enable_ao = False
        assert m_props.is_dirty is True

        s_props = get_save_properties(obj, ensure_synced=True)
        assert s_props is not None
        s_props.min_coord = (-10, 50, -10)
        s_props.max_coord = (20, 90, 20)
        assert s_props.is_dirty is True

        if anchor_state is not None:
            anchor_state.is_editing = True
            anchor_state.target_container = obj.name
            anchor_state.preview_anchor_mc = (12.5, 64.0, -4.5)
            anchor_state.snap_step = "0.5"

        targets = collect_world_save_targets(world_dir)
        assert len(targets) == 1
        t = targets[0]
        assert t["min"] == [-10, 50, -10]
        assert t["max"] == [20, 90, 20]
        assert t["meshing_options"]["weld_mode"] == "per_vertex"
        assert t["meshing_options"]["region_chunks"] == 8
        assert t["meshing_options"]["enable_ao"] is False
        assert t["anchor"]["locked_anchor"] == [8.0, 60.0, 8.0]
        if anchor_state is not None:
            assert t["anchor"]["editing"] is True
            assert t["anchor"]["preview_anchor"] == [12.5, 64.0, -4.5]
            assert abs(t["anchor"]["snap_step"] - 0.5) < 1e-6
    finally:
        if anchor_state is not None:
            anchor_state.is_editing = False
            anchor_state.target_container = ""
        bpy.data.objects.remove(obj, do_unlink=True)


def test_selector_draft_handler_syncs_settings_and_bounds_without_mutating_committed_bounds(tmp_path, monkeypatch):
    from MoziToolKit.operators.save.utils import build_save_selector_draft_handler
    from MoziToolKit.utils.system import save_registry as sr_mod

    monkeypatch.setenv("MOZI_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setattr(sr_mod, "_GLOBAL_REGISTRY", None)
    reg = sr_mod.get_save_registry()

    world_dir = tmp_path / "world_draft"
    world_dir.mkdir()
    uid = "draft-sync-uuid-1"
    reg.register_save(world_dir, save_uuid=uid)

    obj = bpy.data.objects.new("Draft_Castle", None)
    obj["mtk:is_container"] = True
    obj["mtk:container_type"] = "SAVE"
    obj["mtk:container_id"] = uid
    obj["mozi_save_uuid"] = uid
    obj["mtk_dimension"] = "overworld"
    obj["mtk_min_coord"] = [0, 60, 0]
    obj["mtk_max_coord"] = [15, 75, 15]
    bpy.context.collection.objects.link(obj)

    try:
        on_draft = build_save_selector_draft_handler()
        on_draft(
            uid,
            "the_nether",
            (-16, 32, -16),
            (32, 96, 32),
            {
                "weld_mode": "none",
                "region_chunks": 2,
                "enable_ao": False,
                "enable_ctm": False,
                "origin_mode": "manual",
                "origin_anchor": [5.0, 64.0, -5.0],
            },
            {},
        )
        # Meshing options synced live and marked dirty
        assert obj.mozi_meshing.weld_mode == "none"
        assert obj.mozi_meshing.region_chunks == "2"
        assert obj.mozi_meshing.enable_ao is False
        assert obj.mozi_meshing.enable_ctm is False
        assert obj.mozi_meshing.is_dirty is True
        # Draft bounds synced to mozi_save and marked dirty, while committed mtk_* custom props remain untouched
        assert obj.mozi_save.dimension == "the_nether"
        assert tuple(obj.mozi_save.min_coord) == (-16, 32, -16)
        assert tuple(obj.mozi_save.max_coord) == (32, 96, 32)
        assert obj.mozi_save.is_dirty is True
        assert obj["mtk_dimension"] == "overworld"
        assert list(obj["mtk_min_coord"]) == [0, 60, 0]
        assert list(obj["mtk_max_coord"]) == [15, 75, 15]
    finally:
        bpy.data.objects.remove(obj, do_unlink=True)


def test_selector_anchor_preview_spawns_helper_and_commit_anchor_recenters(tmp_path, monkeypatch):
    from MoziToolKit.bridge.meshing_options import read_container_anchor, write_container_anchor
    from MoziToolKit.operators.anchor import (
        cleanup_anchor_edit,
        get_anchor_edit_state,
        get_anchor_helper,
        remove_all_anchor_helpers,
    )
    from MoziToolKit.operators.save.utils import (
        build_save_selector_commit_anchor_handler,
        build_save_selector_draft_handler,
    )
    from MoziToolKit.utils.system import save_registry as sr_mod

    monkeypatch.setenv("MOZI_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setattr(sr_mod, "_GLOBAL_REGISTRY", None)
    reg = sr_mod.get_save_registry()

    world_dir = tmp_path / "world_anchor_sync"
    world_dir.mkdir()
    uid = "anchor-sync-uuid-1"
    reg.register_save(world_dir, save_uuid=uid)

    obj = bpy.data.objects.new("AnchorSync_Castle", None)
    obj["mtk:is_container"] = True
    obj["mtk:container_type"] = "SAVE"
    obj["mtk:container_id"] = uid
    obj["mozi_save_uuid"] = uid
    obj["mtk_dimension"] = "overworld"
    obj["mtk_min_coord"] = [0, 60, 0]
    obj["mtk_max_coord"] = [15, 75, 15]
    write_container_anchor([obj], (8.0, 60.0, 8.0))
    bpy.context.collection.objects.link(obj)

    try:
        on_draft = build_save_selector_draft_handler()
        on_commit = build_save_selector_commit_anchor_handler()
        state = get_anchor_edit_state(bpy.context)
        assert state is not None

        # 1. Dragging anchor in 3D Selector auto-spawns Blender `[MTK Anchor]` Helper Empty
        on_draft(
            uid,
            "overworld",
            (0, 60, 0),
            (15, 75, 15),
            {"origin_mode": "manual", "origin_anchor": [12.0, 62.0, 6.0]},
            {
                "locked_anchor": [8.0, 60.0, 8.0],
                "editing": True,
                "preview_anchor": [12.0, 62.0, 6.0],
                "snap_step": 0.5,
            },
        )
        assert state.is_editing is True
        assert state.target_container == obj.name
        assert state.snap_step == "0.5"
        assert tuple(round(v, 3) for v in state.preview_anchor_mc) == (12.0, 62.0, 6.0)
        helper = get_anchor_helper(bpy.context)
        assert helper is not None
        assert helper.parent is obj

        # 2. Cancelling anchor edit in 3D Selector cleans up Blender's Helper Empty
        on_draft(
            uid,
            "overworld",
            (0, 60, 0),
            (15, 75, 15),
            {"origin_mode": "manual", "origin_anchor": [8.0, 60.0, 8.0]},
            {
                "locked_anchor": [8.0, 60.0, 8.0],
                "editing": False,
                "preview_anchor": None,
                "snap_step": 0.5,
            },
        )
        assert state.is_editing is False
        assert get_anchor_helper(bpy.context) is None

        # 3. CommitAnchor from 3D Selector applies new anchor in-place cleanly
        msg = on_commit(uid, (14.0, 64.0, 4.0), True)
        assert "AnchorSync_Castle" in (msg or "")
        assert read_container_anchor(obj) == (14.0, 64.0, 4.0)
        assert state.is_editing is False
    finally:
        cleanup_anchor_edit(context=bpy.context, restore_selection=False)
        remove_all_anchor_helpers()
        bpy.data.objects.remove(obj, do_unlink=True)


def test_launch_3d_selector_reuses_same_world_and_opens_second_world(tmp_path, monkeypatch):
    from MoziToolKit.bridge import selector as sel_mod

    world_a = tmp_path / "WorldA"
    world_b = tmp_path / "WorldB"
    world_a.mkdir()
    world_b.mkdir()

    starts = []
    updates = []
    closes = []

    def _fake_start(self):
        starts.append(self.world_dir)
        self._native = type(
            "_FakeNative",
            (),
            {
                "is_running": lambda _s: True,
                "update_session": lambda _s, **kw: updates.append((self.world_dir, kw)) or True,
                "send_close": lambda _s: True,
                "close": lambda _s: closes.append(self.world_dir),
            },
        )()

    monkeypatch.setattr(sel_mod.SelectorSession, "start", _fake_start)
    sel_mod._ACTIVE_SESSIONS.clear()

    try:
        s1 = sel_mod.launch_3d_selector(
            world_dir=world_a,
            cache_path=None,
            dimension="overworld",
            on_apply=lambda *a: "ok",
        )
        # Re-opening the same world must reuse & focus_and_update, NOT close/restart.
        s1_again = sel_mod.launch_3d_selector(
            world_dir=world_a,
            cache_path=None,
            dimension="the_nether",
            on_apply=lambda *a: "ok2",
        )
        assert s1_again is s1
        assert starts == [world_a.resolve()]
        assert closes == []
        assert len(updates) == 1
        assert updates[0][0] == world_a.resolve()
        assert updates[0][1]["dimension"] == "the_nether"
        assert updates[0][1]["focus"] is True

        # Opening a different world creates a second live session without closing World A.
        s2 = sel_mod.launch_3d_selector(
            world_dir=world_b,
            cache_path=None,
            dimension="overworld",
            on_apply=lambda *a: "ok_b",
        )
        assert s2 is not s1
        assert len(sel_mod._ACTIVE_SESSIONS) == 2
        assert starts == [world_a.resolve(), world_b.resolve()]
        assert closes == []
    finally:
        for s in list(sel_mod._ACTIVE_SESSIONS):
            s.close()
        sel_mod._ACTIVE_SESSIONS.clear()
