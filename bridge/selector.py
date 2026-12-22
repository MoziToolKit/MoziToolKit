"""
MoziToolKit 3D Selector Blender Bridge.

Thin Blender host adapter over the standalone `libmtk_selector` wheel and `libmtk_py.LocalIpcServer`:
1. Extracts the active Blender theme (`preferences.themes[0]`), UI scale, and language.
2. Delegates OS process launch, binary discovery, and zero-network local IPC (`ipc://`) to `libmtk_selector` + `libmtk_py`.
3. Pumps bidirectional control-plane events (`draft_updated` / `target_selected` / `apply` / `apply_and_close` / `cancel`)
   on Blender's main thread via `bpy.app.timers` and pushes live Blender edits back immediately.
"""

from __future__ import annotations

from contextlib import contextmanager
import logging
from pathlib import Path
import time
from typing import Any, Callable, Dict, Iterator, Optional, Tuple

from .engine import get_libmtk, get_libmtk_selector, get_selector_api_error

logger = logging.getLogger("MoziToolKit.Bridge.Selector")

_SELECTOR_SYNC_GUARD_DEPTH: int = 0


def is_selector_sync_guarded() -> bool:
    """Returns True while Blender is applying an inbound 3D Selector draft update (suppresses echo)."""
    return _SELECTOR_SYNC_GUARD_DEPTH > 0


@contextmanager
def selector_sync_guard() -> Iterator[None]:
    """Prevents Blender property callbacks from echoing inbound Selector updates back over IPC."""
    global _SELECTOR_SYNC_GUARD_DEPTH
    _SELECTOR_SYNC_GUARD_DEPTH += 1
    try:
        yield
    finally:
        _SELECTOR_SYNC_GUARD_DEPTH = max(0, _SELECTOR_SYNC_GUARD_DEPTH - 1)


ApplyCallback = Callable[
    [
        Optional[str],
        str,
        Tuple[int, int, int],
        Tuple[int, int, int],
        Dict[str, Any],
        bool,
    ],
    Optional[str],
]
DraftUpdatedCallback = Callable[
    [
        Optional[str],
        str,
        Optional[Tuple[int, int, int]],
        Optional[Tuple[int, int, int]],
        Dict[str, Any],
        Dict[str, Any],
    ],
    None,
]
TargetSelectedCallback = Callable[[Optional[str]], None]
CommitAnchorCallback = Callable[[str, Tuple[float, float, float], bool], Optional[str]]
TargetsProvider = Callable[[], list[Dict[str, Any]]]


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


def resolve_selector_translation_file(language: Optional[str]) -> Optional[Path]:
    """Resolves the best matching `i18n/selector/<locale>.json` pack for Blender's active language."""
    if not language:
        return None
    tr_dir = Path(__file__).resolve().parent.parent / "i18n" / "selector"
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
        "panel_bg": [0.188, 0.188, 0.188, 1.0],
        "panel_header": [0.157, 0.157, 0.157, 1.0],
        "topbar_bg": [0.157, 0.157, 0.157, 1.0],
        "statusbar_bg": [0.118, 0.118, 0.118, 1.0],
        "window_bg": [0.157, 0.157, 0.157, 1.0],
        "input_bg": [0.157, 0.157, 0.157, 1.0],
        "panel_outline": [0.239, 0.239, 0.239, 1.0],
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
                # (`panel_back`, `panel_header`, `panel_outline`, `panel_active`).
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

                    raw_panel_outline = getattr(ui, "panel_outline", None)
                    if raw_panel_outline is not None:
                        po = _rgba(raw_panel_outline, tuple(palette["panel_outline"]))
                        if po[3] > 0.02:
                            palette["panel_outline"] = _blend_over(po, palette["panel_bg"])
                        else:
                            palette["panel_outline"] = _opaque(
                                _rgba(getattr(ui, "editor_border", None), tuple(palette["panel_outline"]))
                            )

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

                    wmenu = getattr(ui, "wcol_menu_back", None)
                    if wmenu is not None:
                        raw_menu = _rgba(getattr(wmenu, "inner", None), tuple(palette["panel_bg"]))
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
        logger.debug("Falling back to default selector theme snapshot: %s", exc)

    return {
        "theme": palette,
        "ui_scale": ui_scale,
        "language": language,
    }


class AsyncApplyPending:
    """Sentinel returned by an `on_apply` handler that took ownership of async completion.

    The handler (or the Blender modal / streaming task it launched) must call
    `session.finish_apply(ok, message)` once work actually finishes or fails.
    """

    __slots__ = ("message",)

    def __init__(self, message: str = "Syncing...") -> None:
        self.message = message


class SelectorSession:
    """Blender main-thread timer adapter around a `libmtk_selector.SelectorSession`."""

    _POLL_INTERVAL_S = 0.033
    _TOPOLOGY_SYNC_EVERY_TICKS = 12  # ~400ms fallback scan for add/delete/rename/Shift+D
    _MIN_PUSH_INTERVAL_S = 0.030

    def __init__(
        self,
        *,
        world_dir: Path,
        cache_path: Optional[Path],
        on_apply: ApplyCallback,
        on_draft_updated: Optional[DraftUpdatedCallback] = None,
        on_target_selected: Optional[TargetSelectedCallback] = None,
        on_commit_anchor: Optional[CommitAnchorCallback] = None,
        dimension: Optional[str] = None,
        initial_selection: Optional[Tuple[Tuple[int, int, int], Tuple[int, int, int]]] = None,
        window_title: Optional[str] = None,
        meshing_options: Optional[Dict[str, Any]] = None,
        active_target_id: Optional[str] = None,
        targets_provider: Optional[TargetsProvider] = None,
        context: Any = None,
    ) -> None:
        self.world_dir = Path(world_dir).resolve()
        self.cache_path = Path(cache_path).resolve() if cache_path else None
        self.on_apply = on_apply
        self.on_draft_updated = on_draft_updated
        self.on_target_selected = on_target_selected
        self.on_commit_anchor = on_commit_anchor
        self.dimension = dimension
        self.initial_selection = initial_selection
        self.window_title = window_title
        self.meshing_options = dict(meshing_options) if meshing_options else None
        self.active_target_id = str(active_target_id) if active_target_id else None
        self._targets_provider: TargetsProvider = targets_provider or (lambda: [])
        self._last_targets: list[Dict[str, Any]] = []
        self._awaiting_new_target_prev_ids: Optional[set[str]] = None
        self._poll_tick_count: int = 0
        self._host_revision: int = 0
        self._last_draft_revision: int = 0
        self._host_state_dirty: bool = False
        self._last_host_push_ts: float = 0.0
        self._apply_in_flight: bool = False
        self._close_after_apply: bool = False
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

        mtk = get_libmtk()
        if mtk is None:
            raise RuntimeError(
                "libmtk_py is required to host the OS local IPC channel for the 3D Selector."
            )

        skin_cache_dir: Optional[Path] = None
        try:
            from .assets import get_cache_dir

            sc = get_cache_dir(None) / "skins"
            if sc.is_dir():
                skin_cache_dir = sc
        except Exception:
            skin_cache_dir = None

        self._last_targets = self._targets_provider()
        translation_file = resolve_selector_translation_file(self._theme_snap["language"])
        ipc_server = mtk.LocalIpcServer(prefix="mtk-selector")
        try:
            native: sel.SelectorSession = sel.open_session(
                world_dir=self.world_dir,
                cache_path=self.cache_path,
                skin_cache_dir=skin_cache_dir,
                dimension=self.dimension,
                initial_selection=self.initial_selection,
                window_title=self.window_title,
                translation_file=translation_file,
                ui_scale=self._theme_snap["ui_scale"],
                theme=self._theme_snap["theme"],
                meshing_options=self.meshing_options,
                targets=self._last_targets,
                active_target_id=self.active_target_id,
                ipc_server=ipc_server,
            )
        except Exception:
            try:
                ipc_server.close()
            except Exception:
                pass
            raise
        self._native = native

        import bpy

        bpy.app.timers.register(self._poll_timer, first_interval=self._POLL_INTERVAL_S)

    def send_status(self, *, busy: bool, message: str) -> None:
        if self._native is not None:
            self._native.send_status(busy=busy, message=message)

    def notify_host_state_changed(self, *, immediate: bool = True) -> None:
        """Marks Blender host state dirty and flushes a `state_sync` frame immediately when unthrottled."""
        if self._closed or self._native is None or is_selector_sync_guarded():
            return
        self._host_state_dirty = True
        if immediate and (time.monotonic() - self._last_host_push_ts) >= self._MIN_PUSH_INTERVAL_S:
            self._sync_targets_to_selector()

    def finish_apply(self, ok: bool, message: str) -> None:
        """Completes an in-flight apply operation and unlocks the 3D Selector UI."""
        self._apply_in_flight = False
        close_after = self._close_after_apply
        self._close_after_apply = False
        if self._closed or self._native is None:
            return
        if not ok:
            self._awaiting_new_target_prev_ids = None
        self.send_status(busy=False, message=message)
        self._sync_targets_to_selector(force=True)
        if ok and close_after:
            self.close()

    def _sync_targets_to_selector(self, *, force: bool = False) -> None:
        if self._native is None or self._closed:
            return
        self._host_state_dirty = False
        fresh = self._targets_provider()
        if self._awaiting_new_target_prev_ids is not None:
            new_ids = [
                item["id"]
                for item in fresh
                if item["id"] not in self._awaiting_new_target_prev_ids
            ]
            if new_ids:
                self._awaiting_new_target_prev_ids = None
                self._last_targets = fresh
                self._host_revision += 1
                self._last_host_push_ts = time.monotonic()
                self._native.send_state_sync(
                    fresh,
                    revision=self._host_revision,
                    active_target_id=new_ids[-1],
                )
                return

        if force or fresh != self._last_targets:
            self._last_targets = fresh
            self._host_revision += 1
            self._last_host_push_ts = time.monotonic()
            self._native.send_state_sync(fresh, revision=self._host_revision)

    def _poll_timer(self) -> Optional[float]:
        if self._closed or self._native is None:
            return None

        did_apply = False
        latest_draft: Optional[Dict[str, Any]] = None
        for event in self._native.poll_events():
            mtype = event.get("type")
            if mtype == "draft_updated":
                rev = int(event.get("revision") or 0)
                if rev == 0 or rev > self._last_draft_revision:
                    if rev > self._last_draft_revision:
                        self._last_draft_revision = rev
                    latest_draft = event
            elif mtype == "target_selected":
                if self.on_target_selected is not None:
                    try:
                        with selector_sync_guard():
                            self.on_target_selected(event.get("target_id"))
                    except Exception:
                        logger.exception("Selector target_selected callback failed")
            elif mtype == "commit_anchor":
                if self.on_commit_anchor is not None:
                    target_id = str(event.get("target_id") or "")
                    anchor_mc = tuple(event["anchor_mc"])
                    compensate = bool(event.get("compensate_in_place", True))
                    if target_id:
                        try:
                            with selector_sync_guard():
                                msg = self.on_commit_anchor(target_id, anchor_mc, compensate)
                            self.send_status(busy=False, message=str(msg) if msg else "Anchor updated")
                            self._sync_targets_to_selector(force=True)
                        except Exception as exc:
                            logger.exception("Selector commit_anchor callback failed")
                            self.send_status(busy=False, message=f"Anchor error: {exc}")
                            self._sync_targets_to_selector(force=True)
            elif mtype in ("apply", "apply_and_close"):
                if self._apply_in_flight:
                    self.send_status(busy=True, message="Syncing...")
                    continue
                did_apply = True
                close_after = bool(event.get("close_after"))
                target_id = event.get("target_id")
                dim = str(event.get("dimension") or "overworld")
                min_t = tuple(event["min"])
                max_t = tuple(event["max"])
                meshing_opts = dict(event.get("meshing_options") or {})
                if not target_id:
                    current = self._targets_provider()
                    self._last_targets = current
                    self._awaiting_new_target_prev_ids = {item["id"] for item in current}
                else:
                    self._awaiting_new_target_prev_ids = None
                self._apply_in_flight = True
                self._close_after_apply = close_after
                self.send_status(busy=True, message="Syncing...")
                try:
                    result = self.on_apply(target_id, dim, min_t, max_t, meshing_opts, close_after)
                    if isinstance(result, AsyncApplyPending):
                        if result.message:
                            self.send_status(busy=True, message=result.message)
                    else:
                        self.finish_apply(True, str(result) if result else "Synced")
                        if self._closed:
                            return None
                except Exception as exc:
                    logger.exception("Selector apply callback failed")
                    self.finish_apply(False, f"Error: {exc}")
            elif mtype == "cancel":
                self.close()
                return None

        # Coalesce rapid drag/slider draft updates and apply only the newest frame without echo.
        if latest_draft is not None and not did_apply and not self._apply_in_flight:
            if self.on_draft_updated is not None:
                try:
                    with selector_sync_guard():
                        self.on_draft_updated(
                            latest_draft.get("target_id"),
                            str(latest_draft.get("dimension") or "overworld"),
                            latest_draft.get("min"),
                            latest_draft.get("max"),
                            dict(latest_draft.get("meshing_options") or {}),
                            dict(latest_draft.get("anchor") or {}),
                        )
                    # Snapshot the updated Blender state so the next topology check does not bounce it back.
                    self._last_targets = self._targets_provider()
                    self._host_state_dirty = False
                except Exception:
                    logger.exception("Selector draft_updated callback failed")

        self._poll_tick_count += 1
        should_push_dirty = (
            self._host_state_dirty
            and (time.monotonic() - self._last_host_push_ts) >= self._MIN_PUSH_INTERVAL_S
        )
        if (
            did_apply
            or should_push_dirty
            or self._awaiting_new_target_prev_ids is not None
            or (self._poll_tick_count % self._TOPOLOGY_SYNC_EVERY_TICKS == 0)
        ):
            self._sync_targets_to_selector()

        if not self._native.is_running():
            rc = self._native.exit_code()
            if rc not in (None, 0):
                tail = self._native.recent_stderr()
                logger.warning("mtk-selector exited with code %s%s", rc, f":\n{tail}" if tail else "")
            self.close()
            return None

        return self._POLL_INTERVAL_S

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            import bpy

            if bpy.app.timers.is_registered(self._poll_timer):
                bpy.app.timers.unregister(self._poll_timer)
        except Exception:
            pass
        if self._native is not None:
            try:
                self._native.send_close()
            except Exception:
                pass
            self._native.close()
            self._native = None
        _ACTIVE_SESSIONS.discard(self)


_ACTIVE_SESSIONS: set[SelectorSession] = set()


def notify_selector_host_state_changed(*, immediate: bool = True) -> None:
    """Notifies all open 3D Selector sessions that Blender container settings/bounds/anchor changed."""
    if not _ACTIVE_SESSIONS or is_selector_sync_guarded():
        return
    for sess in list(_ACTIVE_SESSIONS):
        try:
            sess.notify_host_state_changed(immediate=immediate)
        except Exception as exc:
            logger.debug("Selector host sync notification failed: %s", exc)


def launch_3d_selector(
    *,
    world_dir: Path,
    cache_path: Optional[Path],
    on_apply: ApplyCallback,
    on_draft_updated: Optional[DraftUpdatedCallback] = None,
    on_target_selected: Optional[TargetSelectedCallback] = None,
    on_commit_anchor: Optional[CommitAnchorCallback] = None,
    dimension: Optional[str] = None,
    initial_selection: Optional[Tuple[Tuple[int, int, int], Tuple[int, int, int]]] = None,
    window_title: Optional[str] = None,
    meshing_options: Optional[Dict[str, Any]] = None,
    active_target_id: Optional[str] = None,
    targets_provider: Optional[TargetsProvider] = None,
    context: Any = None,
) -> SelectorSession:
    """Starts a new `mtk-selector` window attached to this Blender session.

    Closes any pre-existing selector window bound to the same `world_dir` first so two
    windows can never fight over the same set of Blender save containers.
    """
    resolved_world = Path(world_dir).resolve()
    for existing in list(_ACTIVE_SESSIONS):
        if existing.world_dir == resolved_world:
            existing.close()

    session = SelectorSession(
        world_dir=resolved_world,
        cache_path=cache_path,
        on_apply=on_apply,
        on_draft_updated=on_draft_updated,
        on_target_selected=on_target_selected,
        on_commit_anchor=on_commit_anchor,
        dimension=dimension,
        initial_selection=initial_selection,
        window_title=window_title,
        meshing_options=meshing_options,
        active_target_id=active_target_id,
        targets_provider=targets_provider,
        context=context,
    )
    _ACTIVE_SESSIONS.add(session)
    bind_fn = getattr(on_apply, "bind_session", None)
    if callable(bind_fn):
        bind_fn(session)
    try:
        session.start()
    except Exception:
        session.close()
        raise
    return session


def close_selector_sessions_for_world(world_dir: Path) -> int:
    """Closes any active selector sessions bound to `world_dir`. Returns count closed."""
    resolved_world = Path(world_dir).resolve()
    closed = 0
    for sess in list(_ACTIVE_SESSIONS):
        if sess.world_dir == resolved_world:
            sess.close()
            closed += 1
    return closed


def close_all_selector_sessions() -> None:
    """Terminates any running selector windows (called on addon unregister)."""
    for sess in list(_ACTIVE_SESSIONS):
        sess.close()
    from . import engine as _engine

    sel = _engine._libmtk_selector
    if sel is not None:
        sel.close_all_sessions()


__all__ = [
    "AsyncApplyPending",
    "SelectorSession",
    "close_all_selector_sessions",
    "close_selector_sessions_for_world",
    "extract_blender_theme_snapshot",
    "is_selector_available",
    "is_selector_sync_guarded",
    "launch_3d_selector",
    "notify_selector_host_state_changed",
    "resolve_selector_binary",
    "resolve_selector_translation_file",
    "selector_sync_guard",
]
