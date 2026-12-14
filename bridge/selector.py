"""
MoziToolKit 3D Selector Blender Bridge.

Thin Blender host adapter over the standalone `libmtk_selector` wheel:
1. Extracts the active Blender theme (`preferences.themes[0]`), UI scale, and language.
2. Delegates OS process launch, binary discovery, and loopback JSONL IPC to `libmtk_selector`.
3. Pumps `apply` / `apply_and_close` / `cancel` events on Blender's main thread via `bpy.app.timers`.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from .engine import get_libmtk_selector, get_selector_api_error

logger = logging.getLogger("MoziToolKit.Bridge.Selector")

ApplyCallback = Callable[[str, Tuple[int, int, int], Tuple[int, int, int], bool], Optional[str]]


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


def resolve_selector_binary() -> Optional[Path]:
    """Locates the native `mtk-selector` executable via the `libmtk_selector` wheel."""
    sel = get_libmtk_selector()
    if sel is None:
        return None
    return sel.binary_path()


def is_selector_available() -> bool:
    """Returns True when the `libmtk_selector` wheel and its native binary are available."""
    sel = get_libmtk_selector()
    return sel is not None and bool(sel.is_available())


def extract_blender_theme_snapshot(context: Any = None) -> Dict[str, Any]:
    """Extracts active Blender theme colors, UI scale, and UI language for `mtk-selector`."""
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
        "panel_bg": [0.188, 0.188, 0.188, 0.94],
        "panel_header": [0.157, 0.157, 0.157, 0.96],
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

                if v3d is not None:
                    space = getattr(v3d, "space", None)
                    grads = getattr(space, "gradients", None) if space else None
                    if grads is not None:
                        palette["viewport_bg_high"] = _rgba(
                            getattr(grads, "high_gradient", None), tuple(palette["viewport_bg_high"])
                        )
                        palette["viewport_bg_low"] = _rgba(
                            getattr(grads, "gradient", None), tuple(palette["viewport_bg_low"])
                        )
                    pcols = getattr(space, "panelcolors", None) if space else None
                    if pcols is not None:
                        palette["panel_bg"] = _rgba(
                            getattr(pcols, "back", None), tuple(palette["panel_bg"])
                        )
                        palette["panel_header"] = _rgba(
                            getattr(pcols, "header", None), tuple(palette["panel_header"])
                        )
                    palette["grid"] = _rgba(getattr(v3d, "grid", None), tuple(palette["grid"]))
                    palette["selection_outline"] = _rgba(
                        getattr(v3d, "object_selected", None), tuple(palette["selection_outline"])
                    )
                    palette["selection_active"] = _rgba(
                        getattr(v3d, "object_active", None), tuple(palette["selection_active"])
                    )

                if ui is not None:
                    palette["axis_x"] = _rgba(getattr(ui, "axis_x", None), tuple(palette["axis_x"]))
                    palette["axis_y"] = _rgba(getattr(ui, "axis_y", None), tuple(palette["axis_y"]))
                    palette["axis_z"] = _rgba(getattr(ui, "axis_z", None), tuple(palette["axis_z"]))

                    wreg = getattr(ui, "wcol_regular", None)
                    if wreg is not None:
                        palette["widget_bg"] = _rgba(
                            getattr(wreg, "inner", None), tuple(palette["widget_bg"])
                        )
                        palette["widget_bg_active"] = _rgba(
                            getattr(wreg, "inner_sel", None), tuple(palette["widget_bg_active"])
                        )
                        palette["widget_outline"] = _rgba(
                            getattr(wreg, "outline", None), tuple(palette["widget_outline"])
                        )
                        palette["text"] = _rgba(getattr(wreg, "text", None), tuple(palette["text"]))
                        palette["text_active"] = _rgba(
                            getattr(wreg, "text_sel", None), tuple(palette["text_active"])
                        )

                    wtog = getattr(ui, "wcol_toggle", None)
                    if wtog is not None:
                        palette["accent"] = _rgba(
                            getattr(wtog, "inner_sel", None), tuple(palette["accent"])
                        )

                if info is not None:
                    palette["error"] = _rgba(
                        getattr(info, "info_error", None), tuple(palette["error"])
                    )
                    palette["warning"] = _rgba(
                        getattr(info, "info_warning", None), tuple(palette["warning"])
                    )

                pbg = palette["panel_bg"]
                luma = 0.2126 * pbg[0] + 0.7152 * pbg[1] + 0.0722 * pbg[2]
                palette["is_dark"] = luma < 0.5
    except Exception as exc:
        logger.debug("Falling back to default selector theme snapshot: %s", exc)

    return {
        "theme": palette,
        "ui_scale": ui_scale,
        "language": language,
    }


class SelectorSession:
    """Blender main-thread timer adapter around a `libmtk_selector.SelectorSession`."""

    def __init__(
        self,
        *,
        world_dir: Path,
        cache_path: Optional[Path],
        on_apply: ApplyCallback,
        dimension: Optional[str] = None,
        initial_selection: Optional[Tuple[Tuple[int, int, int], Tuple[int, int, int]]] = None,
        window_title: Optional[str] = None,
        context: Any = None,
    ) -> None:
        self.world_dir = Path(world_dir).resolve()
        self.cache_path = Path(cache_path).resolve() if cache_path else None
        self.on_apply = on_apply
        self.dimension = dimension
        self.initial_selection = initial_selection
        self.window_title = window_title
        self._theme_snap = extract_blender_theme_snapshot(context)
        self._native: Optional[Any] = None
        self._closed = False

    def start(self) -> None:
        sel = get_libmtk_selector()
        if sel is None:
            detail = get_selector_api_error()
            msg = (
                "libmtk_selector wheel is not available. Reinstall the matching MoziToolKit "
                "package (or in development mode build with `cargo build-selector`), or uncheck "
                "'Use 3D Selector UI' to enter coordinates manually."
            )
            if detail:
                msg = f"{detail}\n{msg}"
            raise FileNotFoundError(msg)

        skin_cache_dir: Optional[Path] = None
        try:
            from .assets import get_cache_dir

            sc = get_cache_dir(None) / "skins"
            if sc.is_dir():
                skin_cache_dir = sc
        except Exception:
            skin_cache_dir = None

        native: sel.SelectorSession = sel.open_session(
            world_dir=self.world_dir,
            cache_path=self.cache_path,
            skin_cache_dir=skin_cache_dir,
            dimension=self.dimension,
            initial_selection=self.initial_selection,
            window_title=self.window_title,
            language=self._theme_snap["language"],
            ui_scale=self._theme_snap["ui_scale"],
            theme=self._theme_snap["theme"],
        )
        self._native = native

        import bpy

        bpy.app.timers.register(self._poll_timer, first_interval=0.1)

    def send_status(self, *, busy: bool, message: str) -> None:
        if self._native is not None:
            self._native.send_status(busy=busy, message=message)

    def _poll_timer(self) -> Optional[float]:
        if self._closed or self._native is None:
            return None

        for event in self._native.poll_events():
            mtype = event.get("type")
            if mtype in ("apply", "apply_and_close"):
                close_after = bool(event.get("close_after"))
                dim = str(event.get("dimension") or "overworld")
                min_t = tuple(event["min"])
                max_t = tuple(event["max"])
                self.send_status(busy=True, message="Syncing...")
                try:
                    status_msg = self.on_apply(dim, min_t, max_t, close_after) or "Synced"
                    self.send_status(busy=False, message=status_msg)
                except Exception as exc:
                    logger.exception("Selector apply callback failed")
                    self.send_status(busy=False, message=f"Error: {exc}")
                if close_after:
                    self.close()
                    return None
            elif mtype == "cancel":
                self.close()
                return None

        if not self._native.is_running():
            rc = self._native.exit_code()
            if rc not in (None, 0):
                tail = self._native.recent_stderr()
                logger.warning("mtk-selector exited with code %s%s", rc, f":\n{tail}" if tail else "")
            self.close()
            return None

        return 0.1

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._native is not None:
            self._native.close()
            self._native = None
        _ACTIVE_SESSIONS.discard(self)


_ACTIVE_SESSIONS: set[SelectorSession] = set()


def launch_3d_selector(
    *,
    world_dir: Path,
    cache_path: Optional[Path],
    on_apply: ApplyCallback,
    dimension: Optional[str] = None,
    initial_selection: Optional[Tuple[Tuple[int, int, int], Tuple[int, int, int]]] = None,
    window_title: Optional[str] = None,
    context: Any = None,
) -> SelectorSession:
    """Starts a new `mtk-selector` window attached to this Blender session."""
    session = SelectorSession(
        world_dir=world_dir,
        cache_path=cache_path,
        on_apply=on_apply,
        dimension=dimension,
        initial_selection=initial_selection,
        window_title=window_title,
        context=context,
    )
    _ACTIVE_SESSIONS.add(session)
    try:
        session.start()
    except Exception:
        session.close()
        raise
    return session


def close_all_selector_sessions() -> None:
    """Terminates any running selector windows (called on addon unregister)."""
    for sess in list(_ACTIVE_SESSIONS):
        sess.close()
    sel = get_libmtk_selector()
    if sel is not None:
        sel.close_all_sessions()


__all__ = [
    "SelectorSession",
    "close_all_selector_sessions",
    "extract_blender_theme_snapshot",
    "is_selector_available",
    "launch_3d_selector",
    "resolve_selector_binary",
]
