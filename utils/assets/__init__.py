"""
MoziToolKit Utils: Asset Management & Processing Subsystem.

Contains host-level asset helpers including cache directory resolvers and execution guards.
"""

from __future__ import annotations

from ...bridge.assets.cache import get_cache_dir
from .cache_ops import (
    clear_cache,
    format_bytes,
    get_cache_stats,
    invalidate_cache_stats_memo,
    open_cache_folder,
    prune_cache,
)
from .guard import (
    begin_cache_task,
    can_execute_asset_pipeline,
    check_asset_cache_status,
    end_cache_task,
    ensure_pipeline_assets_ready_sync,
    get_cache_lock_state,
    get_ui_asset_cache_status,
    has_valid_vanilla_pack,
    is_cache_read_blocked,
    is_cache_write_blocked,
    prepare_asset_context,
    run_task_with_asset_guard,
    snapshot_pack_config,
)

__all__ = [
    # Cache utils
    "get_cache_dir",
    "format_bytes",
    "get_cache_stats",
    "invalidate_cache_stats_memo",
    "clear_cache",
    "prune_cache",
    "open_cache_folder",
    # Guards
    "has_valid_vanilla_pack",
    "can_execute_asset_pipeline",
    "check_asset_cache_status",
    "get_ui_asset_cache_status",
    "prepare_asset_context",
    "ensure_pipeline_assets_ready_sync",
    "run_task_with_asset_guard",
    "snapshot_pack_config",
    "begin_cache_task",
    "end_cache_task",
    "get_cache_lock_state",
    "is_cache_write_blocked",
    "is_cache_read_blocked",
]
