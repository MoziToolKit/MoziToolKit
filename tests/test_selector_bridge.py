"""Real Blender host tests for the MoziToolKit 3D Save Selector bridge & UI hooks."""

from __future__ import annotations

import bpy

from MoziToolKit.bridge.selector import (
    extract_blender_theme_snapshot,
    resolve_selector_binary,
    resolve_selector_translation_file,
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


def test_resolve_selector_binary_finds_built_binary():
    from MoziToolKit.bridge.engine import REQUIRED_SELECTOR_API_VERSION, get_libmtk_selector

    sel = get_libmtk_selector()
    assert sel is not None
    assert sel.api_version() == REQUIRED_SELECTOR_API_VERSION
    res = resolve_selector_binary()
    assert res is not None
    assert res.is_file()
    assert res.name.startswith("mtk-selector")


def test_resolve_selector_translation_file_maps_blender_locales():
    import json

    en_path = resolve_selector_translation_file("en_US")
    zh_hans = resolve_selector_translation_file("zh_HANS")
    zh_cn = resolve_selector_translation_file("zh_CN")
    assert en_path is not None and en_path.name == "en_US.json"
    assert zh_hans is not None and zh_hans.name == "zh_HANS.json"
    assert zh_cn == zh_hans
    assert resolve_selector_translation_file("xx_UNKNOWN") is None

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
                "origin_centered": False,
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
