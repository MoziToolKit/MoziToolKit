"""
Operators for Asset Precompilation, Cache Management, and Environment checks.
"""

import time
from typing import Optional
import bpy
from ..bridge.assets import (
    precompile_stack,
    precompile_stack_async,
)
from ..utils.assets import (
    begin_cache_task,
    can_execute_asset_pipeline,
    check_asset_cache_status,
    clear_cache,
    end_cache_task,
    format_bytes,
    get_cache_stats,
    invalidate_cache_stats_memo,
    is_cache_write_blocked,
    open_cache_folder,
    prepare_asset_context,
    prune_cache,
)
from ..utils.system import get_prefs
from ..utils.async_task import AsyncTask, ModalTaskRunner
from ..utils.progress import BlenderProgressReporter, blender_progress_scope


def _report_precompile_result(operator, res) -> None:
    models_cnt = res.get("models", res.get("baked_models", 0))
    duration = res.get("duration_seconds", 0.0)
    warnings = res.get("warnings") or []
    summary_msg = (
        f"Compiled {res.get('pack_count', 0)} packs: "
        f"{res.get('atlas_chunks', 0)} atlas chunks, "
        f"{models_cnt} models in {duration:.2f}s"
    )
    pruned_pkgs = int(res.get("pruned_packages", 0) or 0)
    pruned_bytes = int(res.get("pruned_bytes", 0) or 0)
    if pruned_pkgs > 0:
        summary_msg += f" (pruned {pruned_pkgs} old cache(s), freed {format_bytes(pruned_bytes)})"
    operator.report({'INFO'}, summary_msg)
    if warnings:
        preview = "; ".join(warnings[:3])
        more = f" (+{len(warnings) - 3} more; see console log)" if len(warnings) > 3 else ""
        operator.report(
            {'WARNING'},
            f"{len(warnings)} oversized animated texture(s) fell back to static: {preview}{more}",
        )


class MOZI_OT_precompile_cache(bpy.types.Operator):
    """Precompile and rebuild the complete Atlas and Model caches via libmtk."""

    bl_idname = "mozi.precompile_cache"
    bl_label = "Precompile Stack Caches"
    bl_options = {"REGISTER"}

    run_async: bpy.props.BoolProperty(
        name="Run Asynchronously",
        description="Run calculation in non-blocking background thread with live status bar progress",
        default=True,
        options={"HIDDEN"},
    )  # type: ignore

    _runner: Optional[ModalTaskRunner] = None

    @classmethod
    def poll(cls, context):
        prefs = get_prefs(context)
        can_run, reason = can_execute_asset_pipeline(prefs)
        if not can_run:
            if hasattr(cls, "poll_message_set"):
                cls.poll_message_set(reason)
            return False
        blocked, lock_reason = is_cache_write_blocked(prefs)
        if blocked:
            if hasattr(cls, "poll_message_set"):
                cls.poll_message_set(lock_reason)
            return False
        return True

    def invoke(self, context, event):
        return self.execute(context)

    def execute(self, context):
        prefs = get_prefs(context)
        title = "Precompiling Assets"

        can_run, reason = can_execute_asset_pipeline(prefs)
        if not can_run:
            self.report({'WARNING'}, reason)
            return {'CANCELLED'}

        blocked, lock_reason = is_cache_write_blocked(prefs)
        if blocked:
            self.report({'WARNING'}, lock_reason)
            return {'CANCELLED'}

        status = check_asset_cache_status(prefs)
        if status in ("NO_PACKS", "NO_VANILLA"):
            self.report({'WARNING'}, reason)
            return {'CANCELLED'}

        # Resolve stack/cache dir/thread count on the main thread; the worker must
        # not read bpy RNA or call get_cache_dir().
        asset_context = prepare_asset_context(prefs)
        raw_threads = getattr(prefs, "thread_count", 0) if prefs is not None else 0
        num_threads = raw_threads if isinstance(raw_threads, int) and not isinstance(raw_threads, bool) and raw_threads > 0 else None

        # Synchronous fallback for CLI / tests when run_async is explicitly False
        if not self.run_async:
            try:
                with blender_progress_scope(context, total=100, title=title) as reporter:
                    res = precompile_stack(
                        prefs,
                        num_threads=num_threads,
                        progress_callback=reporter.on_progress,
                        stack=asset_context["stack"],
                        cache_dir=asset_context["cache_dir"],
                        max_cache_size_mb=asset_context.get("max_cache_size_mb"),
                    )

                _report_precompile_result(self, res)
                return {'FINISHED'}
            except Exception as e:
                self.report({'ERROR'}, f"Failed to precompile asset caches: {e}")
                return {'CANCELLED'}

        # Asynchronous non-blocking modal execution (UI mode)
        try:
            task_token, task_guard = begin_cache_task(
                prefs,
                exclusive=True,
                reason="Precompiling asset cache",
                cache_dir=asset_context["cache_dir"],
            )
        except Exception as e:
            self.report({'WARNING'}, str(e))
            return {'CANCELLED'}

        task = AsyncTask(
            target=precompile_stack,
            kwargs={
                "prefs": prefs,
                "num_threads": num_threads,
                "stack": asset_context["stack"],
                "cache_dir": asset_context["cache_dir"],
                "resolve_prefs": False,
                "max_cache_size_mb": asset_context.get("max_cache_size_mb"),
            },
        )

        def on_success(res):
            # Refresh stats only; do not mutate active scene image datablocks or materials
            try:
                get_cache_stats(prefs, force_refresh=True)
            except Exception:
                pass
            _report_precompile_result(self, res)

        reporter = BlenderProgressReporter(context=context, total=100, title=title)
        try:
            self._runner = ModalTaskRunner(
                operator=self,
                context=context,
                task=task,
                reporter=reporter,
                on_success=on_success,
                title=title,
            )
            self._runner.on_cleanup = lambda: end_cache_task(task_token, task_guard)
            return self._runner.start()
        except Exception:
            end_cache_task(task_token, task_guard)
            raise

    def modal(self, context, event):
        if self._runner is not None:
            return self._runner.modal(event)
        return {'FINISHED'}


class MOZI_OT_clear_cache(bpy.types.Operator):
    """Clear all precompiled MoziToolKit caches."""

    bl_idname = "mozi.clear_cache"
    bl_label = "Clear Precompiled Cache"
    bl_options = {"REGISTER"}

    @classmethod
    def poll(cls, context):
        prefs = get_prefs(context)
        blocked, lock_reason = is_cache_write_blocked(prefs)
        if blocked:
            if hasattr(cls, "poll_message_set"):
                cls.poll_message_set(lock_reason)
            return False
        return True

    def execute(self, context):
        prefs = get_prefs(context)
        blocked, lock_reason = is_cache_write_blocked(prefs)
        if blocked:
            self.report({'WARNING'}, lock_reason)
            return {'CANCELLED'}
        try:
            cleared_bytes = clear_cache(prefs) or 0
            try:
                from ..utils.assets.guard import invalidate_guard_cache
                invalidate_guard_cache()
            except Exception:
                pass
            try:
                invalidate_cache_stats_memo()
                get_cache_stats(prefs, force_refresh=True)
            except Exception:
                pass

            if hasattr(context, "window_manager") and context.window_manager:
                for window in getattr(context.window_manager, "windows", []):
                    screen = getattr(window, "screen", None)
                    if screen:
                        for area in getattr(screen, "areas", []):
                            area.tag_redraw()
            elif hasattr(context, "area") and context.area:
                context.area.tag_redraw()

            mb = cleared_bytes / (1024 * 1024)
            self.report({'INFO'}, f"Cleared {mb:.2f} MB of precompiled caches.")
            return {'FINISHED'}
        except Exception as e:
            self.report({'ERROR'}, f"Failed to clear caches: {e}")
            return {'CANCELLED'}


class MOZI_OT_open_cache_folder(bpy.types.Operator):
    """Open the directory containing precompiled caches in the system file manager."""

    bl_idname = "mozi.open_cache_folder"
    bl_label = "Open Cache Folder"
    bl_options = {"REGISTER"}

    def execute(self, context):
        prefs = get_prefs(context)
        try:
            path = open_cache_folder(prefs)
            self.report({'INFO'}, f"Opened cache directory: {path}")
            return {'FINISHED'}
        except Exception as e:
            self.report({'ERROR'}, f"Failed to open cache directory: {e}")
            return {'CANCELLED'}


class MOZI_OT_open_preferences(bpy.types.Operator):
    """Open MoziToolKit Add-on Preferences."""

    bl_idname = "mozi.open_preferences"
    bl_label = "Open Preferences"
    bl_options = {"REGISTER"}

    tab: bpy.props.StringProperty(
        name="Tab",
        description="Preferences tab to open",
        default="MISC",
    )

    def execute(self, context):
        try:
            bpy.ops.screen.userpref_show("INVOKE_DEFAULT")
        except Exception:
            pass
        prefs = get_prefs(context)
        if prefs and hasattr(prefs, "active_tab"):
            prefs.active_tab = self.tab
        return {"FINISHED"}


class MOZI_OT_refresh_cache_stats(bpy.types.Operator):
    """Refresh the calculated cache size and file count statistics."""

    bl_idname = "mozi.refresh_cache_stats"
    bl_label = "Refresh Cache Stats"
    bl_options = {"REGISTER"}

    def execute(self, context):
        prefs = get_prefs(context)
        get_cache_stats(prefs, force_refresh=True)
        self.report({'INFO'}, "Cache statistics refreshed.")
        return {'FINISHED'}


class MOZI_OT_prune_cache(bpy.types.Operator):
    """Evict oldest precompiled caches down to the configured cache size limit."""

    bl_idname = "mozi.prune_cache"
    bl_label = "Prune Old Caches"
    bl_options = {"REGISTER"}

    @classmethod
    def poll(cls, context):
        prefs = get_prefs(context)
        blocked, lock_reason = is_cache_write_blocked(prefs)
        if blocked:
            if hasattr(cls, "poll_message_set"):
                cls.poll_message_set(lock_reason)
            return False
        return True

    def execute(self, context):
        prefs = get_prefs(context)
        blocked, lock_reason = is_cache_write_blocked(prefs)
        if blocked:
            self.report({'WARNING'}, lock_reason)
            return {'CANCELLED'}
        try:
            res = prune_cache(prefs)
            get_cache_stats(prefs, force_refresh=True)
            removed = int(res.get("removed_packages", 0)) + int(res.get("removed_auxiliary_files", 0))
            freed = int(res.get("freed_bytes", 0))
            if removed > 0:
                self.report({'INFO'}, f"Pruned {removed} old cache file(s), freed {format_bytes(freed)}.")
            else:
                self.report({'INFO'}, "Cache usage is already within the configured limit.")
            return {'FINISHED'}
        except Exception as e:
            self.report({'ERROR'}, f"Failed to prune caches: {e}")
            return {'CANCELLED'}


OPERATOR_CLASSES = (
    MOZI_OT_precompile_cache,
    MOZI_OT_clear_cache,
    MOZI_OT_prune_cache,
    MOZI_OT_open_cache_folder,
    MOZI_OT_refresh_cache_stats,
    MOZI_OT_open_preferences,
)
OPERATORS_CLASSES = OPERATOR_CLASSES
