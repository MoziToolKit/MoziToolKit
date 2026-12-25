"""
Shared Blender host glue for the unified `libmtk_gui` / `mtk-gui` native sidecar suite.

Provides:
- Binary discovery (`resolve_gui_binary`, `is_gui_available`)
- External JSON translation pack resolution (`resolve_gui_translation_file`)
- Active Blender theme & UI scale snapshot extraction (`extract_blender_theme_snapshot`)
- Global child-process shutdown hook (`close_all_gui_sessions`)
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from .engine import get_libmtk_gui

logger = logging.getLogger("MoziToolKit.Bridge.GUI")


def _rgba(color: Any, default: Tuple[float, float, float, float]) -> list[float]:
    """Converts a Blender Color/RGBA sequence into a 4-element float list `[r, g, b, a]`."""
    if color is None:
        return list(default)
    try:
        vals = [float(v) for v in color]
    except Exception:
        return list(default)
    if len(vals) >= 4:
        return vals[:4]
    if len(vals) == 3:
        return [vals[0], vals[1], vals[2], default[3]]
    return list(default)


def _blend_over(fg: list[float], bg: list[float]) -> list[float]:
    """Alpha-composites `fg` over opaque `bg` to produce a solid `[r, g, b, 1.0]` color."""
    a = max(0.0, min(1.0, float(fg[3])))
    return [
        fg[0] * a + bg[0] * (1.0 - a),
        fg[1] * a + bg[1] * (1.0 - a),
        fg[2] * a + bg[2] * (1.0 - a),
        1.0,
    ]


def _opaque(color: list[float]) -> list[float]:
    return [color[0], color[1], color[2], 1.0]


def resolve_gui_binary() -> Optional[Path]:
    """Locates the native `mtk-gui` executable via the `libmtk_gui` wheel."""
    gui = get_libmtk_gui()
    if gui is None:
        return None
    return gui.binary_path()


def is_gui_available() -> bool:
    """Returns True when the `libmtk_gui` wheel and its native binary are available."""
    gui = get_libmtk_gui()
    return gui is not None and bool(gui.is_available())


_LOCALE_ALIASES: Dict[str, str] = {
    "zh": "zh_hans",
    "zh_cn": "zh_hans",
    "zh_sg": "zh_hans",
    "zh_hans_cn": "zh_hans",
    "zh_hans_sg": "zh_hans",
    "zh_tw": "zh_hant",
    "zh_hk": "zh_hant",
    "zh_mo": "zh_hant",
    "zh_hant_tw": "zh_hant",
    "zh_hant_hk": "zh_hant",
}


def resolve_gui_translation_file(domain: str, language: Optional[str]) -> Optional[Path]:
    """Resolves the best matching `i18n/<domain>/<locale>.json` pack for Blender's active language."""
    if not domain or not language:
        return None
    tr_dir = Path(__file__).resolve().parent.parent / "i18n" / domain
    if not tr_dir.is_dir():
        return None

    available: Dict[str, Path] = {
        p.stem.lower(): p for p in sorted(tr_dir.glob("*.json")) if p.is_file()
    }
    if not available:
        return None

    norm = language.strip().split(".")[0].split("@")[0].replace("-", "_").lower()
    if not norm:
        return None

    if norm in available:
        return available[norm]

    alias = _LOCALE_ALIASES.get(norm)
    if alias and alias in available:
        return available[alias]

    primary = norm.split("_")[0]
    if primary in available:
        return available[primary]

    prefix = f"{primary}_"
    for stem, path in available.items():
        if stem.startswith(prefix):
            return path

    return None


def extract_blender_theme_snapshot(context: Any = None) -> Dict[str, Any]:
    """Extracts active Blender theme colors, UI scale, and UI language for `mtk-gui` tools."""
    palette: Dict[str, Any] = {
        "is_dark": True,
        "viewport_bg_high": [0.239, 0.239, 0.239, 1.0],
        "viewport_bg_low": [0.157, 0.157, 0.157, 1.0],
        "grid": [0.329, 0.329, 0.329, 0.50],
        "selection_outline": [0.929, 0.341, 0.0, 1.0],
        "selection_active": [1.0, 0.627, 0.157, 1.0],
        "axis_x": [0.96, 0.21, 0.32, 1.0],
        "axis_y": [0.44, 0.78, 0.18, 1.0],
        "axis_z": [0.18, 0.52, 0.96, 1.0],
        "region_bg": [0.188, 0.188, 0.188, 1.0],
        "panel_bg": [0.239, 0.239, 0.239, 1.0],
        "panel_header": [0.239, 0.239, 0.239, 1.0],
        "panel_sub_bg": [0.208, 0.208, 0.208, 1.0],
        "topbar_bg": [0.188, 0.188, 0.188, 1.0],
        "statusbar_bg": [0.114, 0.114, 0.114, 1.0],
        "window_bg": [0.094, 0.094, 0.094, 1.0],
        "menu_bg": [0.157, 0.157, 0.157, 1.0],
        "input_bg": [0.329, 0.329, 0.329, 1.0],
        "panel_outline": [0.290, 0.290, 0.290, 1.0],
        "widget_emboss": [0.0, 0.0, 0.0, 0.15],
        "editor_border": [0.086, 0.086, 0.086, 1.0],
        "widget_bg": [0.329, 0.329, 0.329, 1.0],
        "widget_bg_active": [0.278, 0.447, 0.702, 1.0],
        "widget_outline": [0.239, 0.239, 0.239, 1.0],
        "text": [0.902, 0.902, 0.902, 1.0],
        "text_active": [1.0, 1.0, 1.0, 1.0],
        "accent": [0.278, 0.447, 0.702, 1.0],
        "error": [0.85, 0.18, 0.22, 1.0],
        "warning": [0.90, 0.60, 0.12, 1.0],
    }
    ui_scale = 1.0
    language = "en_US"

    try:
        import bpy

        ctx = context or getattr(bpy, "context", None)
        prefs = getattr(ctx, "preferences", None) if ctx else None
        if prefs is not None:
            view = getattr(prefs, "view", None)
            if view is not None:
                raw_scale = getattr(view, "ui_scale", 1.0)
                if isinstance(raw_scale, (int, float)) and raw_scale > 0.25:
                    ui_scale = float(raw_scale)
                raw_lang = getattr(view, "language", "en_US")
                if isinstance(raw_lang, str) and raw_lang and raw_lang != "DEFAULT":
                    language = raw_lang
                elif raw_lang == "DEFAULT":
                    try:
                        loc = bpy.app.translations.locale
                        if isinstance(loc, str) and loc:
                            language = loc
                    except Exception:
                        pass

            themes = getattr(prefs, "themes", None)
            if themes and len(themes) > 0:
                t = themes[0]
                v3d = getattr(t, "view_3d", None)
                ui = getattr(t, "user_interface", None)
                info = getattr(t, "info", None)
                topbar = getattr(t, "topbar", None)
                statusbar = getattr(t, "statusbar", None)
                props = getattr(t, "properties", None)

                props_space = getattr(props, "space", None) if props else None
                region_back = (
                    _opaque(_rgba(getattr(props_space, "back", None), tuple(palette["panel_bg"])))
                    if props_space is not None
                    else list(palette["panel_bg"])
                )

                if v3d is not None:
                    space = getattr(v3d, "space", None)
                    grads = getattr(space, "gradients", None) if space else None
                    if grads is not None:
                        bg_high = _rgba(
                            getattr(grads, "high_gradient", None), tuple(palette["viewport_bg_high"])
                        )
                        palette["viewport_bg_high"] = _opaque(bg_high)
                        bg_type = getattr(grads, "background_type", "SINGLE_COLOR")
                        if bg_type == "SINGLE_COLOR":
                            palette["viewport_bg_low"] = list(palette["viewport_bg_high"])
                        else:
                            palette["viewport_bg_low"] = _opaque(
                                _rgba(
                                    getattr(grads, "gradient", None),
                                    tuple(palette["viewport_bg_low"]),
                                )
                            )
                    palette["grid"] = _rgba(getattr(v3d, "grid", None), tuple(palette["grid"]))
                    palette["selection_outline"] = _rgba(
                        getattr(v3d, "object_selected", None), tuple(palette["selection_outline"])
                    )
                    palette["selection_active"] = _rgba(
                        getattr(v3d, "object_active", None), tuple(palette["selection_active"])
                    )

                # Blender 5.x unified panel chrome onto `themes[0].user_interface`
                # (`panel_back`, `panel_header`, `panel_sub_back`, `panel_outline`, `editor_border`).
                palette["region_bg"] = list(region_back)
                if ui is not None:
                    raw_panel_back = getattr(ui, "panel_back", None)
                    if raw_panel_back is not None:
                        pb = _rgba(raw_panel_back, tuple(region_back))
                        palette["panel_bg"] = _blend_over(pb, region_back) if pb[3] < 0.99 else _opaque(pb)
                    else:
                        palette["panel_bg"] = list(region_back)

                    raw_panel_header = getattr(ui, "panel_header", None)
                    if raw_panel_header is not None:
                        ph = _rgba(raw_panel_header, tuple(palette["panel_bg"]))
                        palette["panel_header"] = (
                            _blend_over(ph, palette["panel_bg"]) if ph[3] < 0.99 else _opaque(ph)
                        )
                    else:
                        palette["panel_header"] = list(palette["panel_bg"])

                    raw_panel_sub = getattr(ui, "panel_sub_back", None)
                    if raw_panel_sub is not None:
                        ps = _rgba(raw_panel_sub, tuple(palette["panel_sub_bg"]))
                        palette["panel_sub_bg"] = (
                            _blend_over(ps, palette["panel_bg"]) if ps[3] < 0.99 else _opaque(ps)
                        )

                    raw_editor_border = getattr(ui, "editor_border", None)
                    if raw_editor_border is not None:
                        palette["editor_border"] = _opaque(
                            _rgba(raw_editor_border, tuple(palette["editor_border"]))
                        )

                    raw_emboss = getattr(ui, "widget_emboss", None)
                    if raw_emboss is not None:
                        palette["widget_emboss"] = _rgba(
                            raw_emboss, tuple(palette["widget_emboss"])
                        )

                    raw_panel_outline = getattr(ui, "panel_outline", None)
                    if raw_panel_outline is not None:
                        po = _rgba(raw_panel_outline, tuple(palette["panel_outline"]))
                        if po[3] > 0.02:
                            palette["panel_outline"] = _blend_over(po, palette["panel_bg"])
                        else:
                            palette["panel_outline"] = list(palette["editor_border"])

                    palette["axis_x"] = _rgba(getattr(ui, "axis_x", None), tuple(palette["axis_x"]))
                    palette["axis_y"] = _rgba(getattr(ui, "axis_y", None), tuple(palette["axis_y"]))
                    palette["axis_z"] = _rgba(getattr(ui, "axis_z", None), tuple(palette["axis_z"]))

                    wreg = getattr(ui, "wcol_regular", None)
                    if wreg is not None:
                        palette["widget_bg"] = _opaque(
                            _rgba(getattr(wreg, "inner", None), tuple(palette["widget_bg"]))
                        )
                        palette["widget_bg_active"] = _opaque(
                            _rgba(
                                getattr(wreg, "inner_sel", None),
                                tuple(palette["widget_bg_active"]),
                            )
                        )
                        raw_wout = _rgba(
                            getattr(wreg, "outline", None), tuple(palette["widget_outline"])
                        )
                        palette["widget_outline"] = (
                            _blend_over(raw_wout, palette["panel_bg"])
                            if raw_wout[3] < 0.99
                            else _opaque(raw_wout)
                        )
                        palette["text"] = _opaque(
                            _rgba(getattr(wreg, "text", None), tuple(palette["text"]))
                        )
                        palette["text_active"] = _opaque(
                            _rgba(getattr(wreg, "text_sel", None), tuple(palette["text_active"]))
                        )

                    wnum = getattr(ui, "wcol_num", None)
                    if wnum is not None:
                        raw_num = _rgba(getattr(wnum, "inner", None), tuple(palette["panel_header"]))
                        palette["input_bg"] = (
                            _blend_over(raw_num, palette["panel_bg"])
                            if raw_num[3] < 0.99
                            else _opaque(raw_num)
                        )
                    else:
                        palette["input_bg"] = list(palette["panel_header"])

                    wmenu = getattr(ui, "wcol_menu", None)
                    if wmenu is not None:
                        raw_menu_btn = _rgba(getattr(wmenu, "inner", None), tuple(palette["menu_bg"]))
                        palette["menu_bg"] = (
                            _blend_over(raw_menu_btn, palette["panel_bg"])
                            if raw_menu_btn[3] < 0.99
                            else _opaque(raw_menu_btn)
                        )

                    wmenu_back = getattr(ui, "wcol_menu_back", None)
                    if wmenu_back is not None:
                        raw_menu = _rgba(
                            getattr(wmenu_back, "inner", None), tuple(palette["panel_bg"])
                        )
                        palette["window_bg"] = (
                            _blend_over(raw_menu, palette["panel_bg"])
                            if raw_menu[3] < 0.99
                            else _opaque(raw_menu)
                        )
                    else:
                        palette["window_bg"] = list(palette["panel_bg"])

                    wtog = getattr(ui, "wcol_toggle", None)
                    raw_accent = getattr(wtog, "inner_sel", None) if wtog is not None else None
                    if raw_accent is not None:
                        acc = _rgba(raw_accent, tuple(palette["accent"]))
                        palette["accent"] = (
                            _blend_over(acc, palette["panel_bg"]) if acc[3] < 0.99 else _opaque(acc)
                        )
                    elif getattr(ui, "panel_active", None) is not None:
                        palette["accent"] = _opaque(
                            _rgba(getattr(ui, "panel_active", None), tuple(palette["accent"]))
                        )

                # Top toolbar & bottom status bar colors directly from Blender regions.
                topbar_space = getattr(topbar, "space", None) if topbar else None
                v3d_space = getattr(v3d, "space", None) if v3d else None
                raw_topbar = (
                    getattr(topbar_space, "header", None)
                    if topbar_space is not None
                    else getattr(v3d_space, "header", None)
                )
                if raw_topbar is not None:
                    tb = _rgba(raw_topbar, tuple(palette["panel_header"]))
                    palette["topbar_bg"] = (
                        _blend_over(tb, palette["panel_bg"]) if tb[3] < 0.99 else _opaque(tb)
                    )
                else:
                    palette["topbar_bg"] = list(palette["panel_header"])

                status_space = getattr(statusbar, "space", None) if statusbar else None
                raw_status = getattr(status_space, "header", None) if status_space is not None else None
                if raw_status is not None:
                    sb = _rgba(raw_status, tuple(palette["topbar_bg"]))
                    palette["statusbar_bg"] = (
                        _blend_over(sb, palette["panel_bg"]) if sb[3] < 0.99 else _opaque(sb)
                    )
                else:
                    palette["statusbar_bg"] = list(palette["topbar_bg"])

                if info is not None:
                    palette["error"] = _opaque(
                        _rgba(getattr(info, "info_error", None), tuple(palette["error"]))
                    )
                    palette["warning"] = _opaque(
                        _rgba(getattr(info, "info_warning", None), tuple(palette["warning"]))
                    )

                pbg = palette["panel_bg"]
                luma = 0.2126 * pbg[0] + 0.7152 * pbg[1] + 0.0722 * pbg[2]
                palette["is_dark"] = luma < 0.5
    except Exception as exc:
        logger.debug("Falling back to default GUI theme snapshot: %s", exc)

    return {
        "theme": palette,
        "ui_scale": ui_scale,
        "language": language,
    }


def close_all_gui_sessions() -> None:
    """Terminates all running `mtk-gui` child processes launched by this Python session."""
    from . import engine as _engine

    gui = _engine._libmtk_gui
    if gui is not None:
        gui.close_all_sessions()


__all__ = [
    "close_all_gui_sessions",
    "extract_blender_theme_snapshot",
    "is_gui_available",
    "resolve_gui_binary",
    "resolve_gui_translation_file",
]
