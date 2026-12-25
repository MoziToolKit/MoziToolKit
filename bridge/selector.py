"""
MoziToolKit 3D Selector Blender Bridge.

Thin Blender host adapter over the unified `libmtk_gui` wheel (`mtk-gui selector`) and `libmtk_py.LocalIpcServer`:
1. Delegates Blender theme extraction, translation lookup, and binary shutdown to `bridge.gui`.
2. Delegates OS process launch and zero-network local IPC (`ipc://`) to `libmtk_gui` + `libmtk_py`.
3. Pumps bidirectional control-plane events (`draft_updated` / `target_selected` / `apply` / `apply_and_close` / `cancel`)
   on Blender's main thread via `bpy.app.timers` and pushes live Blender edits back immediately.
"""

from __future__ import annotations

from contextlib import contextmanager
import logging
from pathlib import Path
import time
from typing import Any, Callable, Dict, Iterator, Optional, Tuple

from .engine import get_gui_api_error, get_libmtk, get_libmtk_gui
from .gui import (
    close_all_gui_sessions,
    extract_blender_theme_snapshot,
    resolve_gui_translation_file,
)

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


class AsyncApplyPending:
    """Sentinel returned by an `on_apply` handler that took ownership of async completion.

    The handler (or the Blender modal / streaming task it launched) must call
    `session.finish_apply(ok, message)` once work actually finishes or fails.
    """

    __slots__ = ("message",)

    def __init__(self, message: str = "Syncing...") -> None:
        self.message = message


class SelectorSession:
    """Blender main-thread timer adapter around a `libmtk_gui.SelectorSession`."""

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
        gui = get_libmtk_gui()
        if gui is None:
            detail = get_gui_api_error()
            msg = (
                "libmtk_gui wheel is not available. Reinstall the matching MoziToolKit "
                "package (or in development mode build with `cargo build-gui`), or uncheck "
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
        translation_file = resolve_gui_translation_file("selector", self._theme_snap["language"])
        native: gui.SelectorSession = gui.open_selector_session(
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
            ipc_server_factory=lambda: mtk.LocalIpcServer(prefix="mtk-gui-host"),
        )
        self._native = native

        import bpy

        bpy.app.timers.register(self._poll_timer, first_interval=self._POLL_INTERVAL_S)

    def focus_and_update(
        self,
        *,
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
        """Re-binds callbacks, refreshes theme/targets, and raises/hot-updates the open window."""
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
        if targets_provider is not None:
            self._targets_provider = targets_provider
        self._theme_snap = extract_blender_theme_snapshot(context)
        self._last_targets = self._targets_provider()

        skin_cache_dir: Optional[Path] = None
        try:
            from .assets import get_cache_dir

            sc = get_cache_dir(None) / "skins"
            if sc.is_dir():
                skin_cache_dir = sc
        except Exception:
            skin_cache_dir = None

        translation_file = resolve_gui_translation_file("selector", self._theme_snap["language"])
        if self._native is not None:
            self._native.update_session(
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
                focus=True,
            )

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
            elif mtype == "window_faulted":
                logger.error(
                    "mtk-gui selector window faulted for %s: %s",
                    self.world_dir,
                    event.get("error"),
                )
                self.close()
                return None
            elif mtype == "host_recovered":
                logger.warning(
                    "mtk-gui host crashed (code %s) and auto-recovered selector window for %s",
                    event.get("exit_code"),
                    self.world_dir,
                )
                self._sync_targets_to_selector(force=True)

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
                logger.warning("mtk-gui selector exited with code %s%s", rc, f":\n{tail}" if tail else "")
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
    """Opens a `mtk-gui selector` window inside the shared host process, or raises and hot-updates
    the existing live window for the same `world_dir` instead of tearing it down.
    """
    resolved_world = Path(world_dir).resolve()
    for existing in list(_ACTIVE_SESSIONS):
        if existing.world_dir == resolved_world:
            if not existing._closed and existing._native is not None and existing._native.is_running():
                bind_fn = getattr(on_apply, "bind_session", None)
                if callable(bind_fn):
                    bind_fn(existing)
                existing.focus_and_update(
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
                return existing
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
    close_all_gui_sessions()


__all__ = [
    "AsyncApplyPending",
    "SelectorSession",
    "close_all_selector_sessions",
    "close_selector_sessions_for_world",
    "is_selector_sync_guarded",
    "launch_3d_selector",
    "notify_selector_host_state_changed",
    "selector_sync_guard",
]
