"""
Zero-telemetry local diagnostics collector and in-memory log ring buffer.

Captures MoziToolKit logger messages in memory during a Blender session and builds
a sanitized plain-text report suitable for clipboard copy into bug reports.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import logging
import os
import platform
import re
import sys
import threading
from typing import Any, Deque, Dict, List, Optional

import bpy

from ..bridge.diagnostics import get_last_profile
from ..bridge.engine import get_engine_info, get_libmtk
from ..bridge.network import is_online_access_allowed
from .assets import get_cache_lock_state, get_cache_stats
from .system import get_prefs

_LOG_CAPACITY = 250
_LOG_LOCK = threading.Lock()
_LOG_BUFFER: Deque[str] = deque(maxlen=_LOG_CAPACITY)
_HANDLER_INSTANCE: Optional["_DiagnosticsRingHandler"] = None
_LAST_COPIED_REPORT: str = ""

_POSIX_HOME_RE = re.compile(r"/(?:Users|home)/[^/\s'\"]+")
_WIN_HOME_RE = re.compile(r"[A-Za-z]:\\\\Users\\\\[^\\\\\s'\"]+|[A-Za-z]:/Users/[^/\s'\"]+")


def sanitize_diagnostic_text(text: str) -> str:
    """Redacts OS user home paths while preserving project-relative structure."""
    if not text:
        return ""
    out = str(text)
    home_dir = os.path.expanduser("~")
    if home_dir and home_dir not in ("~", "/", "\\"):
        out = out.replace(home_dir, "~")
        out = out.replace(home_dir.replace("\\", "/"), "~")
    out = _POSIX_HOME_RE.sub("~", out)
    out = _WIN_HOME_RE.sub("~", out)
    return out


class _DiagnosticsRingHandler(logging.Handler):
    """Thread-safe in-memory ring buffer handler attached to the MoziToolKit logger."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
        except Exception:
            msg = f"[{record.levelname}] {record.name}: {record.getMessage()}"
        cleaned = sanitize_diagnostic_text(msg)
        with _LOG_LOCK:
            _LOG_BUFFER.append(cleaned)


def install_diagnostics_log_handler() -> None:
    """Attach the ring buffer handler once to the root MoziToolKit logger."""
    global _HANDLER_INSTANCE
    root_logger = logging.getLogger("MoziToolKit")
    if _HANDLER_INSTANCE is not None and _HANDLER_INSTANCE in root_logger.handlers:
        return
    handler = _DiagnosticsRingHandler(level=logging.INFO)
    handler.setFormatter(
        logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%H:%M:%S")
    )
    root_logger.addHandler(handler)
    if root_logger.level == logging.NOTSET:
        root_logger.setLevel(logging.INFO)
    _HANDLER_INSTANCE = handler


def uninstall_diagnostics_log_handler() -> None:
    """Detach the diagnostics ring buffer handler cleanly on unregister."""
    global _HANDLER_INSTANCE
    root_logger = logging.getLogger("MoziToolKit")
    if _HANDLER_INSTANCE is not None and _HANDLER_INSTANCE in root_logger.handlers:
        root_logger.removeHandler(_HANDLER_INSTANCE)
    _HANDLER_INSTANCE = None


def get_recent_logs(limit: int = 80) -> List[str]:
    """Return up to the most recent `limit` sanitized MoziToolKit log lines."""
    with _LOG_LOCK:
        items = list(_LOG_BUFFER)
    if limit <= 0:
        return []
    return items[-limit:]


def get_log_buffer_count() -> int:
    """Return total log lines currently buffered in memory."""
    with _LOG_LOCK:
        return len(_LOG_BUFFER)


def clear_recent_logs() -> None:
    """Clear the in-memory diagnostics log buffer."""
    with _LOG_LOCK:
        _LOG_BUFFER.clear()


def _format_packs_summary(prefs: Any) -> List[str]:
    if prefs is None:
        return ["  (preferences unavailable)"]
    packs = getattr(prefs, "resource_packs", None)
    if not packs:
        return ["  (none configured)"]
    lines: List[str] = []
    for idx, entry in enumerate(packs):
        enabled = bool(getattr(entry, "enabled", False))
        p_type = str(getattr(entry, "pack_type", "UNKNOWN") or "UNKNOWN")
        name = str(getattr(entry, "name", "") or PathLabel(getattr(entry, "path", "")))
        is_valid = bool(getattr(entry, "is_valid", False))
        err = str(getattr(entry, "validation_error", "") or "")
        status = "ON" if enabled else "OFF"
        valid_tag = "valid" if is_valid else f"invalid({sanitize_diagnostic_text(err) or 'unchecked'})"
        lines.append(f"  [{idx}] {status} | {p_type} | {name} | {valid_tag}")
    return lines


def PathLabel(raw_path: Any) -> str:
    text = str(raw_path or "").strip()
    if not text:
        return "<empty>"
    return os.path.basename(text.rstrip("/\\")) or text


def _format_profile_summary(profile: Optional[Dict[str, Any]]) -> List[str]:
    if not profile:
        return ["  (no operation profiled in this session)"]
    lines = [
        (
            f"  operation={profile.get('operation', 'unknown')} "
            f"total={profile.get('total_ms', 0.0)}ms "
            f"(core={profile.get('core_ms', 0.0)}ms, host={profile.get('host_ms', 0.0)}ms) "
            f"at {profile.get('timestamp', '?')}"
        )
    ]
    for stage in (profile.get("stages") or [])[:12]:
        indent = "    " + ("  " * int(stage.get("depth", 0) or 0))
        items = stage.get("items_count")
        items_str = f" items={items}" if items is not None else ""
        lines.append(
            f"{indent}- {stage.get('name', 'stage')}: {stage.get('duration_ms', 0.0)}ms{items_str}"
        )
    return lines


def _format_sync_summary(context: Any) -> List[str]:
    scene = getattr(context, "scene", None) if context is not None else None
    props = getattr(scene, "mozi_sync", None) if scene is not None else None
    if props is None:
        return ["  (Live Sync not initialized in active scene)"]
    return [
        f"  mode={getattr(props, 'sync_mode', '?')} status={getattr(props, 'connection_status', '?')}",
        f"  host={getattr(props, 'server_host', '?')}:{getattr(props, 'server_port', '?')} ipc={getattr(props, 'ipc_instance_id', '') or 'none'}",
        f"  info={sanitize_diagnostic_text(str(getattr(props, 'status_info', '') or 'none'))}",
    ]


def collect_diagnostics_report(context: Any = None, *, max_logs: int = 80) -> str:
    """Collect a zero-telemetry sanitized diagnostic report for troubleshooting."""
    ctx = context or bpy.context
    prefs = get_prefs(ctx)
    engine_info = get_engine_info()
    online_allowed = is_online_access_allowed()

    blender_ver = getattr(bpy.app, "version_string", "Unknown")
    build_hash = getattr(bpy.app, "build_hash", b"")
    if isinstance(build_hash, (bytes, bytearray)):
        build_hash_str = build_hash.decode("ascii", errors="replace")
    else:
        build_hash_str = str(build_hash or "")

    scene = getattr(ctx, "scene", None) if ctx is not None else None
    render_engine = getattr(getattr(scene, "render", None), "engine", "UNKNOWN") if scene else "UNKNOWN"
    ui_lang = getattr(getattr(getattr(ctx, "preferences", None), "view", None), "language", "UNKNOWN") if ctx else "UNKNOWN"

    mtk = get_libmtk()
    threading_summary = "unavailable"
    if mtk is not None and hasattr(mtk, "threading_info"):
        try:
            tinfo = mtk.threading_info()
            threading_summary = (
                f"workers={tinfo.get('workers')} override={tinfo.get('override')} available={tinfo.get('available')}"
            )
        except Exception as exc:
            threading_summary = f"error({exc})"

    try:
        cache_stats = get_cache_stats(prefs)
    except Exception as exc:
        cache_stats = {"error": str(exc)}
    try:
        cache_locked, lock_mode, lock_reason = get_cache_lock_state(prefs)
    except Exception as exc:
        cache_locked, lock_mode, lock_reason = False, "error", str(exc)

    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    sections: List[str] = [
        "=== MoziToolKit Diagnostic Report ===",
        f"Generated: {ts}",
        "",
        "[Environment]",
        f"  OS: {platform.system()} {platform.release()} ({platform.machine()})",
        f"  Platform: {platform.platform()}",
        f"  Python: {sys.version.split()[0]}",
        f"  Blender: {blender_ver} (hash={build_hash_str or 'unknown'})",
        f"  UI Language: {ui_lang} | Render Engine: {render_engine}",
        "",
        "[Addon & Native Core]",
        f"  Addon Version: {engine_info.get('addon_version')} | Channel: {engine_info.get('channel')} | Dev Mode: {engine_info.get('is_dev')}",
        f"  Engine State: {engine_info.get('state')} | Restart Required: {engine_info.get('requires_restart')}",
        f"  Load Mode: {engine_info.get('mode')}",
        f"  libmtk_py: version={engine_info.get('version')} api={engine_info.get('api_version')} available={engine_info.get('available')}",
        f"  libmtk_py path: {sanitize_diagnostic_text(str(engine_info.get('path') or 'None'))}",
        f"  libmtk_blender_dna: version={engine_info.get('dna_version')} api={engine_info.get('dna_api_version')} available={engine_info.get('dna_available')}",
        f"  libmtk_selector: version={engine_info.get('selector_version')} api={engine_info.get('selector_api_version')} available={engine_info.get('selector_available')}",
        f"  libmtk_selector binary: {sanitize_diagnostic_text(str(engine_info.get('selector_binary_path') or 'None'))}",
        f"  DNA Enabled Pref: {getattr(prefs, 'enable_dna_acceleration', None) if prefs else None}",
        f"  API Error: {sanitize_diagnostic_text(str(engine_info.get('api_error') or 'None'))}",
        f"  Import Error: {sanitize_diagnostic_text(str(engine_info.get('import_error') or 'None'))}",
        f"  DNA API Error: {sanitize_diagnostic_text(str(engine_info.get('dna_api_error') or 'None'))}",
        f"  Selector API Error: {sanitize_diagnostic_text(str(engine_info.get('selector_api_error') or 'None'))}",
        "",
        "[Runtime & Policy]",
        f"  Online Access Allowed: {online_allowed}",
        f"  Thread Pref: {getattr(prefs, 'thread_count', None) if prefs else None} | Native Threading: {threading_summary}",
        f"  Adaptation Mode: {getattr(prefs, 'material_render_engine', None) if prefs else None} | SSS: {getattr(prefs, 'material_subsurface_method', None) if prefs else None}",
        "",
        "[Cache & Storage]",
        f"  Path: {sanitize_diagnostic_text(str(cache_stats.get('path', 'unknown')))}",
        (
            f"  Usage: {cache_stats.get('size_formatted', '?')} / {cache_stats.get('limit_formatted', '?')} "
            f"({cache_stats.get('files_count', '?')} files, over_limit={cache_stats.get('over_limit', False)})"
            if "error" not in cache_stats
            else f"  Stats Error: {sanitize_diagnostic_text(str(cache_stats['error']))}"
        ),
        f"  Cache Lock: locked={cache_locked} mode={lock_mode} reason={sanitize_diagnostic_text(str(lock_reason or 'none'))}",
        "",
        "[Resource Packs]",
        *_format_packs_summary(prefs),
        "",
        "[Last Execution Profile]",
        *_format_profile_summary(get_last_profile()),
        "",
        "[Live Sync]",
        *_format_sync_summary(ctx),
        "",
        f"[Recent Logs ({min(max_logs, get_log_buffer_count())} / {get_log_buffer_count()} buffered)]",
    ]

    recent = get_recent_logs(limit=max_logs)
    if recent:
        sections.extend(f"  {line}" for line in recent)
    else:
        sections.append("  (no log entries recorded yet in this session)")

    return "\n".join(sections) + "\n"


def record_copied_diagnostics_report(report: str) -> None:
    """Remember the latest copied diagnostics report in memory for verification."""
    global _LAST_COPIED_REPORT
    _LAST_COPIED_REPORT = report


def get_last_copied_diagnostics_report() -> str:
    """Return the latest diagnostics report produced by the copy operator."""
    return _LAST_COPIED_REPORT
