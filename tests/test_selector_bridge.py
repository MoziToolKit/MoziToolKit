"""Real Blender host tests for the MoziToolKit 3D Save Selector bridge & UI hooks."""

from __future__ import annotations

import bpy

from MoziToolKit.bridge.selector import (
    extract_blender_theme_snapshot,
    resolve_selector_binary,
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
