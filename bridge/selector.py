"""
MoziToolKit 3D Selector Sidecar Bridge (`mtk-selector`).

Handles:
1. Resolving the native `mtk-selector` binary (dev/bin, packaged bin, or sibling cargo target).
2. Extracting the active Blender theme (`preferences.themes[0]`), UI scale, and language.
3. Spawning `mtk-selector --session-stdin` with a loopback JSONL TCP IPC channel and
   polling `apply` / `apply_and_close` / `cancel` events via `bpy.app.timers`.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import queue
import socket
import subprocess
import sys
import threading
from typing import Any, Callable, Dict, Optional, Tuple

logger = logging.getLogger("MoziToolKit.Bridge.Selector")

_ADDON_ROOT = Path(__file__).resolve().parents[1]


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
    """Locates the native `mtk-selector` executable."""
    exe_name = "mtk-selector.exe" if sys.platform == "win32" else "mtk-selector"
    candidates = [
        _ADDON_ROOT / "dev" / "bin" / exe_name,
        _ADDON_ROOT / "bin" / exe_name,
        _ADDON_ROOT.parent / "libmozitoolkit" / "target" / "release" / exe_name,
        _ADDON_ROOT.parent / "libmozitoolkit" / "target" / "debug" / exe_name,
    ]
    for cand in candidates:
        if cand.is_file() and os.access(cand, os.X_OK):
            return cand
    return None


def is_selector_available() -> bool:
    """Returns True when a runnable `mtk-selector` native binary is present."""
    return resolve_selector_binary() is not None


def extract_blender_theme_snapshot(context: Any = None) -> Dict[str, Any]:
    """
    Extracts active Blender theme colors, UI scale, and UI language into a
    JSON-serializable dict matching `mtk-selector`'s `ThemePalette` + UI settings.
    """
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

                # Infer dark/light mode from panel background luminance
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


ApplyCallback = Callable[[str, Tuple[int, int, int], Tuple[int, int, int], bool], Optional[str]]


class SelectorSession:
    """Manages one live `mtk-selector` child process and its loopback JSONL IPC channel."""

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

        self._inbox: "queue.Queue[Dict[str, Any]]" = queue.Queue()
        self._server_sock: Optional[socket.socket] = None
        self._client_sock: Optional[socket.socket] = None
        self._client_lock = threading.Lock()
        self._proc: Optional[subprocess.Popen[bytes]] = None
        self._closed = False

    def start(self) -> None:
        binary = resolve_selector_binary()
        if binary is None:
            raise FileNotFoundError(
                "mtk-selector binary not found. Run `cargo build-selector` (and symlink to MoziToolKit/dev/bin/mtk-selector) "
                "or uncheck 'Use 3D Selector UI' to enter coordinates manually."
            )

        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        srv.settimeout(1.0)
        port = srv.getsockname()[1]
        self._server_sock = srv

        accept_thread = threading.Thread(
            target=self._ipc_loop,
            name="mtk-selector-ipc",
            daemon=True,
        )
        accept_thread.start()

        payload: Dict[str, Any] = {
            "world_dir": str(self.world_dir),
            "cache_path": str(self.cache_path) if self.cache_path else None,
            "dimension": self.dimension,
            "initial_selection": (
                [
                    int(self.initial_selection[0][0]),
                    int(self.initial_selection[0][1]),
                    int(self.initial_selection[0][2]),
                    int(self.initial_selection[1][0]),
                    int(self.initial_selection[1][1]),
                    int(self.initial_selection[1][2]),
                ]
                if self.initial_selection is not None
                else None
            ),
            "ipc_addr": f"127.0.0.1:{port}",
            "window_title": self.window_title,
            "language": self._theme_snap["language"],
            "ui_scale": self._theme_snap["ui_scale"],
            "theme": self._theme_snap["theme"],
        }

        self._proc = subprocess.Popen(
            [str(binary), "--session-stdin"],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        assert self._proc.stdin is not None
        self._proc.stdin.write(json.dumps(payload).encode("utf-8"))
        self._proc.stdin.close()

        import bpy

        bpy.app.timers.register(self._poll_timer, first_interval=0.1)

    def _ipc_loop(self) -> None:
        srv = self._server_sock
        if srv is None:
            return
        client: Optional[socket.socket] = None
        while not self._closed:
            if self._proc is not None and self._proc.poll() is not None:
                break
            try:
                client, _ = srv.accept()
                break
            except socket.timeout:
                continue
            except OSError:
                return

        if client is None:
            return

        with self._client_lock:
            self._client_sock = client

        try:
            with client.makefile("r", encoding="utf-8", errors="replace") as reader:
                for raw_line in reader:
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line)
                        if isinstance(msg, dict):
                            self._inbox.put(msg)
                    except json.JSONDecodeError:
                        continue
        except OSError:
            pass

    def send_status(self, *, busy: bool, message: str) -> None:
        with self._client_lock:
            sock = self._client_sock
        if sock is None:
            return
        try:
            line = json.dumps({"type": "sync_status", "busy": bool(busy), "message": str(message)}) + "\n"
            sock.sendall(line.encode("utf-8"))
        except OSError:
            pass

    def _poll_timer(self) -> Optional[float]:
        if self._closed:
            return None

        while True:
            try:
                msg = self._inbox.get_nowait()
            except queue.Empty:
                break

            mtype = msg.get("type")
            if mtype in ("apply", "apply_and_close"):
                close_after = mtype == "apply_and_close"
                dim = str(msg.get("dimension") or "overworld")
                mn = msg.get("min") or [-64, -64, -64]
                mx = msg.get("max") or [64, 320, 64]
                min_t = (int(mn[0]), int(mn[1]), int(mn[2]))
                max_t = (int(mx[0]), int(mx[1]), int(mx[2]))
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

        if self._proc is not None and self._proc.poll() is not None:
            self.close()
            return None

        return 0.1

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        with self._client_lock:
            if self._client_sock is not None:
                try:
                    self._client_sock.close()
                except OSError:
                    pass
                self._client_sock = None
        if self._server_sock is not None:
            try:
                self._server_sock.close()
            except OSError:
                pass
            self._server_sock = None
        if self._proc is not None and self._proc.poll() is None:
            try:
                self._proc.terminate()
            except OSError:
                pass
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


__all__ = [
    "SelectorSession",
    "close_all_selector_sessions",
    "extract_blender_theme_snapshot",
    "is_selector_available",
    "launch_3d_selector",
    "resolve_selector_binary",
]
