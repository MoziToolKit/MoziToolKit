"""
MoziToolKit Operator: Import Minecraft World / Save.

Provides an open-folder file dialog with bounded 3D coordinate inputs in the sidebar.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import bpy
from bpy.props import BoolProperty, EnumProperty, IntVectorProperty, StringProperty
from bpy_extras.io_utils import ImportHelper

from ...utils.materials.builder.atlas_refresh import reload_atlas_images
from ...bridge.meshing_options import parse_region_chunks
from ...bridge.world import prepare_world_mesh_context
from ...bridge.save import (
    inspect_minecraft_save,
    load_and_mesh_minecraft_save,
    start_save_region_stream,
)
from ...utils.assets import (
    begin_cache_task,
    can_execute_asset_pipeline,
    check_asset_cache_status,
    end_cache_task,
    ensure_pipeline_assets_ready_sync,
    is_cache_read_blocked,
    prepare_asset_context,
    run_task_with_asset_guard,
)
from ...utils.save import (
    apply_imported_save_to_blender,
    apply_streamed_save_to_blender,
    import_save_to_blender,
    load_yefira_selection,
    resolve_world_directory,
)
from ...utils.async_task import AsyncTask, ModalTaskRunner
from ...bridge.diagnostics import format_timing_parts
from ...utils.progress import BlenderProgressReporter
from ..common import CommonMeshingOptionsMixin

logger = logging.getLogger("MoziToolKit.Operators.Save")


def resolve_operator_world_dir(op, context=None) -> Optional[Path]:
    """
    Resolves the active Minecraft world save directory from an operator instance
    and the Blender file browser context.
    """
    candidates = []

    # 1. Check op.filepath
    filepath = getattr(op, "filepath", None)
    if filepath:
        candidates.append(Path(filepath))

    # 2. Check op.directory
    directory = getattr(op, "directory", None)
    if directory:
        candidates.append(Path(directory))

    # 3. Check context file browser space params if available
    if context is not None:
        try:
            space = getattr(context, "space_data", None)
            params = getattr(space, "params", None) if space else None
            if params:
                p_dir = getattr(params, "directory", None)
                p_file = getattr(params, "filename", None)
                if isinstance(p_dir, bytes):
                    p_dir = p_dir.decode("utf-8", errors="ignore")
                if isinstance(p_file, bytes):
                    p_file = p_file.decode("utf-8", errors="ignore")
                if p_dir and p_file:
                    candidates.append(Path(p_dir) / p_file)
                if p_dir:
                    candidates.append(Path(p_dir))
        except Exception:
            pass

    # First pass: look for a directory containing yefira_selection.json
    for cand in candidates:
        world_dir = resolve_world_directory(cand)
        if world_dir and (world_dir / "yefira_selection.json").is_file():
            return world_dir

    # Second pass: look for a valid world root containing level.dat
    for cand in candidates:
        world_dir = resolve_world_directory(cand)
        if world_dir and (world_dir / "level.dat").is_file():
            return world_dir

    # Third pass: return first existing directory
    for cand in candidates:
        try:
            resolved = resolve_world_directory(cand)
            if resolved and resolved.exists():
                return resolved
        except Exception:
            pass

    return None


def apply_yefira_selection_to_op(op, context=None) -> bool:
    """
    Attempts to read yefira_selection.json and apply coordinates and dimension to the operator.
    Safely works on both Python operator instances and Blender RNA OperatorProperties structs.
    """
    world_dir = resolve_operator_world_dir(op, context)
    if not world_dir:
        return False

    selection = load_yefira_selection(world_dir)
    if selection is not None:
        try:
            op.min_coord = selection.min_coord
            op.max_coord = selection.max_coord
            op.dimension = selection.dimension
            return True
        except Exception as exc:
            logger.warning("Failed to assign selection coordinates to operator: %s", exc)
            return False
    return False


def _on_save_import_directory_update(self, context):
    if getattr(self, "use_yefira_selection", False):
        apply_yefira_selection_to_op(self, context)


def _on_use_yefira_selection_update(self, context):
    if getattr(self, "use_yefira_selection", False):
        apply_yefira_selection_to_op(self, context)


_SAVE_INSPECT_CACHE: Optional[Tuple[str, int, Dict[str, Any]]] = None


def _inspect_save_cached(world_dir: Path) -> Optional[Dict[str, Any]]:
    """Inspects level.dat metadata with mtime caching so Operator.draw() never re-reads disk per redraw."""
    global _SAVE_INSPECT_CACHE
    level_dat = world_dir / "level.dat"
    if not level_dat.is_file():
        return None
    try:
        mtime_ns = level_dat.stat().st_mtime_ns
        key_path = str(world_dir)
        if (
            _SAVE_INSPECT_CACHE is not None
            and _SAVE_INSPECT_CACHE[0] == key_path
            and _SAVE_INSPECT_CACHE[1] == mtime_ns
        ):
            return _SAVE_INSPECT_CACHE[2]
        meta = inspect_minecraft_save(world_dir)
        _SAVE_INSPECT_CACHE = (key_path, mtime_ns, meta)
        return meta
    except Exception:
        return None


def _report_import_result(op, dimension: str, stats: Dict[str, Any]) -> None:
    from ...i18n import tr

    msg = (
        f"Imported '{stats['level_name']}' ({dimension}): "
        f"{stats['polygon_count']:,} faces, {stats['voxel_count']:,} voxels "
        f"in {format_timing_parts(stats.get('elapsed_ms', 0.0), stats.get('host_ms', 0.0))}"
    )
    if stats.get("is_pre_flattening"):
        warn_text = tr(
            "Pre-1.13 save: please upgrade once in a newer Minecraft client (1.13+), otherwise some connected blocks may look incomplete."
        )
        logger.warning("%s | %s", msg, warn_text)
        op.report({"WARNING"}, f"{msg} | {warn_text}")
    else:
        op.report({"INFO"}, msg)


class MOZI_OT_import_minecraft_save(bpy.types.Operator, ImportHelper, CommonMeshingOptionsMixin):
    """Import Minecraft Java Edition world save folder (.mca / level.dat) within a bounded 3D selection"""

    bl_idname = "mozi.import_minecraft_save"
    bl_label = "Import Minecraft World"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        try:
            from ...utils.system.dependencies import get_prefs
            prefs = get_prefs(context)
        except Exception:
            prefs = None
        can_run, reason = can_execute_asset_pipeline(prefs)
        if not can_run:
            if hasattr(cls, "poll_message_set"):
                cls.poll_message_set(reason)
            return False
        blocked, lock_reason = is_cache_read_blocked(prefs)
        if blocked:
            if hasattr(cls, "poll_message_set"):
                cls.poll_message_set(lock_reason)
            return False
        return True

    def apply_yefira_selection(self, context=None) -> bool:
        """Attempt to read and apply yefira_selection.json to coordinates and dimension."""
        return apply_yefira_selection_to_op(self, context)

    # Directory picker configuration
    directory: StringProperty(
        name="World Folder",
        description="Select the Minecraft world save folder containing level.dat or region files",
        subtype="DIR_PATH",
        update=_on_save_import_directory_update,
    ) # type: ignore

    use_selector_ui: BoolProperty(
        name="Use 3D Selector UI",
        description="Launch the native 3D Save Selector window to pick bounds visually. Uncheck to enter coordinates manually",
        default=True,
    ) # type: ignore

    use_yefira_selection: BoolProperty(
        name="Auto-fill Yefira Selection",
        description="Automatically fill bounding coordinates and dimension from yefira_selection.json in the save folder",
        default=False,
        update=_on_use_yefira_selection_update,
    ) # type: ignore

    # Filter out non-folders
    filter_folder: BoolProperty(
        default=True,
        options={"HIDDEN"},
    ) # type: ignore

    dimension: EnumProperty(
        name="World Dimension",
        description="World dimension to import from",
        items=[
            ("overworld", "Overworld", "Overworld dimension (region/ or dimensions/minecraft/overworld)"),
            ("the_nether", "The Nether", "Nether dimension (dimensions/minecraft/the_nether)"),
            ("the_end", "The End", "The End dimension (dimensions/minecraft/the_end)"),
        ],
        default="overworld",
    ) # type: ignore

    min_coord: IntVectorProperty(
        name="Min Coordinate",
        description="Minimum block coordinate [X, Y, Z] to import",
        size=3,
        default=(-64, -64, -64),
    ) # type: ignore

    max_coord: IntVectorProperty(
        name="Max Coordinate",
        description="Maximum block coordinate [X, Y, Z] to import",
        size=3,
        default=(64, 320, 64),
    ) # type: ignore

    run_async: BoolProperty(
        name="Run Asynchronously",
        description="Run calculation in non-blocking background thread with live status bar progress",
        default=True,
        options={"HIDDEN"},
    ) # type: ignore

    _runner: Optional[ModalTaskRunner] = None

    def invoke(self, context, event):
        try:
            from ...utils.system.dependencies import get_prefs
            prefs = get_prefs(context)
            self.init_meshing_options_from_prefs(prefs)
            if prefs is not None and hasattr(prefs, "use_3d_selector_ui"):
                self.use_selector_ui = bool(prefs.use_3d_selector_ui)
        except Exception:
            pass
        return ImportHelper.invoke(self, context, event)

    def draw(self, context):
        from ...i18n import tr
        layout = self.layout

        world_dir = resolve_operator_world_dir(self, context)
        save_meta = _inspect_save_cached(world_dir) if world_dir else None
        if save_meta and save_meta.get("is_pre_flattening"):
            box_warn = layout.box()
            box_warn.alert = True
            ver = save_meta.get("version_name") or "Unknown"
            box_warn.label(
                text=f"{tr('Pre-1.13 Save Detected')} ({ver})",
                icon="ERROR",
            )
            box_warn.label(
                text=tr("Upgrade once in Minecraft 1.13+ client for best results"),
            )
            box_warn.label(
                text=tr("Otherwise double chests, stair corners, and fences may disconnect"),
            )

        # 0. 3D Selector UI mode toggle (default checked from global preferences)
        box_sel_mode = layout.box()
        box_sel_mode.prop(self, "use_selector_ui", text=tr("Use 3D Selector UI"), icon="VIEW3D")
        if self.use_selector_ui:
            col_hint = box_sel_mode.column(align=True)
            col_hint.scale_y = 0.85
            col_hint.label(text=tr("Opens native 3D Selector at the player's last location."))
            col_hint.label(text=tr("Selection bounds and meshing options are configured per container inside the 3D Selector."))
            col_hint.label(text=tr("Uncheck to enter dimension, coordinates, and meshing options manually."))
            try:
                from ...bridge.selector import is_selector_available
                if not is_selector_available():
                    row_warn = box_sel_mode.row(align=True)
                    row_warn.alert = True
                    row_warn.label(text=tr("mtk-selector binary not found; uncheck for manual input"), icon="ERROR")
            except Exception:
                pass
        else:
            # 1. Dimension selection
            box_dim = layout.box()
            box_dim.label(text=tr("Dimension"), icon="WORLD")
            box_dim.prop(self, "dimension", text="")

            # 2. 3D Bounding Box selection
            box_coords = layout.box()
            box_coords.label(text=tr("3D Selection Bounds (Blocks)"), icon="SNAP_INCREMENT")

            # Yefira selection integration
            box_coords.prop(self, "use_yefira_selection", text=tr("Auto-fill from Yefira Selection"))

            if self.use_yefira_selection:
                selection = load_yefira_selection(world_dir) if world_dir else None
                if selection is not None:
                    box_coords.label(
                        text=f"{tr('Yefira Selection Detected')}: {selection.dimension}",
                        icon="CHECKMARK",
                    )
                else:
                    box_coords.label(
                        text=tr("No yefira_selection.json found in folder"),
                        icon="INFO",
                    )

            col_coords = box_coords.column(align=True)
            col_coords.prop(self, "min_coord", text=tr("Min Coordinate"))
            col_coords.prop(self, "max_coord", text=tr("Max Coordinate"))

            # Range preview
            dx = abs(self.max_coord[0] - self.min_coord[0]) + 1
            dy = abs(self.max_coord[1] - self.min_coord[1]) + 1
            dz = abs(self.max_coord[2] - self.min_coord[2]) + 1
            vol = dx * dy * dz
            box_coords.label(
                text=f"{tr('Size')}: {dx} × {dy} × {dz} ({vol:,} {tr('blocks')})",
                icon="INFO",
            )

            # 3. Meshing & Shading Options (manual mode only; 3D Selector configures these per container)
            self.draw_meshing_options(layout)

    def execute(self, context):
        world_dir = resolve_operator_world_dir(self, context)
        if not world_dir:
            self.report({"ERROR"}, "Please select a valid Minecraft world save folder.")
            return {"CANCELLED"}

        path = world_dir
        if path.is_file():
            path = path.parent

        if not path.exists():
            self.report({"ERROR"}, f"Folder does not exist: {path}")
            return {"CANCELLED"}

        # If Yefira selection is enabled in manual mode, ensure latest coordinates are applied
        if not self.use_selector_ui and self.use_yefira_selection:
            apply_yefira_selection_to_op(self, context)

        from .utils import NEW_CONTAINER_APPLY_KEY, pop_pending_selector_apply

        pending_apply = (
            pop_pending_selector_apply(NEW_CONTAINER_APPLY_KEY)
            if not self.use_selector_ui
            else None
        )
        _notify_fired = False

        def _notify_selector(ok: bool, msg: str) -> None:
            nonlocal _notify_fired
            if _notify_fired or pending_apply is None or pending_apply.on_done is None:
                return
            _notify_fired = True
            try:
                pending_apply.on_done(ok, msg)
            except Exception as exc:
                logger.debug("Selector import completion callback error: %s", exc)

        try:
            from ...utils.system.dependencies import get_prefs
            prefs = get_prefs()
        except Exception:
            prefs = None

        try:
            from ...utils.system.network import sync_system_proxies
            sync_system_proxies()
        except Exception:
            pass

        # Asset readiness gate: verify valid vanilla client base pack before proceeding
        can_run, reason = can_execute_asset_pipeline(prefs)
        if not can_run:
            self.report({"WARNING"}, reason)
            _notify_selector(False, reason)
            return {"CANCELLED"}
        blocked, lock_reason = is_cache_read_blocked(prefs)
        if blocked:
            self.report({"WARNING"}, lock_reason)
            _notify_selector(False, lock_reason)
            return {"CANCELLED"}

        # Asset readiness gate. Precompilation and asset loading touch bpy, so they
        # must run here on the main thread; the AsyncTask below receives only
        # resolved Python/Rust objects.
        status = check_asset_cache_status(prefs)
        if status in ("NO_PACKS", "NO_VANILLA"):
            self.report({"WARNING"}, reason)
            _notify_selector(False, reason)
            return {"CANCELLED"}
        if status in ("MISSING", "STALE"):
            try:
                self.report({"INFO"}, f"Asset cache is {status.lower()}; automatically precompiling before importing...")
                success, _ = ensure_pipeline_assets_ready_sync(prefs)
            except Exception as e:
                self.report({"ERROR"}, f"Failed to precompile assets: {e}")
                _notify_selector(False, f"Failed to precompile assets: {e}")
                return {"CANCELLED"}
            if not success:
                self.report({"ERROR"}, "Failed to precompile assets.")
                _notify_selector(False, "Failed to precompile assets.")
                return {"CANCELLED"}
            status = "READY"

        # Interactive 3D Selector UI path (when checked in UI mode)
        if self.use_selector_ui and self.run_async:
            from ...bridge.assets import get_active_cache_package_path
            from ...bridge.meshing_options import read_meshing_options_from_prefs
            from ...bridge.selector import launch_3d_selector
            from .utils import (
                build_save_selector_apply_handler,
                build_save_selector_commit_anchor_handler,
                build_save_selector_draft_handler,
                collect_world_save_targets,
            )

            cache_path = get_active_cache_package_path(prefs)
            default_opts = read_meshing_options_from_prefs(prefs)
            on_apply = build_save_selector_apply_handler(
                world_dir=path,
                import_opts=default_opts,
            )
            on_draft_updated = build_save_selector_draft_handler()
            on_commit_anchor = build_save_selector_commit_anchor_handler()

            try:
                launch_3d_selector(
                    world_dir=path,
                    cache_path=cache_path,
                    meshing_options=default_opts,
                    on_apply=on_apply,
                    on_draft_updated=on_draft_updated,
                    on_commit_anchor=on_commit_anchor,
                    targets_provider=lambda: collect_world_save_targets(path),
                    context=context,
                )
            except FileNotFoundError as exc:
                self.report({"WARNING"}, str(exc))
                return {"CANCELLED"}
            except Exception as exc:
                logger.exception("Failed launching 3D Selector")
                self.report({"ERROR"}, f"Failed launching 3D Selector: {exc}")
                return {"CANCELLED"}

            self.report({"INFO"}, f"Opened 3D Selector for '{path.name}'")
            return {"FINISHED"}

        asset_context = prepare_asset_context(prefs)
        mesh_context = prepare_world_mesh_context(prefs, enable_animated_textures=self.enable_animated_textures)

        min_c = tuple(self.min_coord)
        max_c = tuple(self.max_coord)

        force_import = getattr(self, "force", False)
        unknown_strat = getattr(prefs, "unknown_block_strategy", "FALLBACK_CUBE") if prefs else "FALLBACK_CUBE"
        region_chunks_prop = getattr(self, "region_chunks", "4")
        rc = parse_region_chunks(region_chunks_prop, default=0)

        from ...bridge.meshing_options import resolve_origin_anchor_for_bounds

        resolved_anchor = resolve_origin_anchor_for_bounds(
            getattr(self, "origin_mode", "bottom_center"),
            getattr(self, "origin_anchor", (0.0, 0.0, 0.0)),
            bounds=(min_c, max_c),
        )

        # Synchronous fallback for CLI / tests when run_async is explicitly False
        if not self.run_async:
            task_token = None
            task_guard = None
            try:
                from ...utils.progress import blender_progress_scope

                task_token, task_guard = begin_cache_task(
                    prefs,
                    exclusive=False,
                    reason=f"Importing {self.dimension}",
                    cache_dir=asset_context.get("cache_dir"),
                )
                with blender_progress_scope(context, total=100, title=f"Import {self.dimension}") as reporter:
                    obj, stats = import_save_to_blender(
                        world_dir=path,
                        dimension=self.dimension,
                        min_block=min_c,
                        max_block=max_c,
                        context=context,
                        prefs=prefs,
                        enable_ao=self.enable_ao,
                        mesh_fluids=self.mesh_fluids,
                        weld_mode=self.weld_mode,
                        origin_anchor=resolved_anchor,
                        enable_ctm=self.enable_ctm,
                        enable_animated_textures=self.enable_animated_textures,
                        smooth_biome_blend=self.smooth_biome_blend,
                        enable_greedy_meshing=self.enable_greedy_meshing,
                        force=force_import,
                        unknown_block_strategy=unknown_strat,
                        progress_callback=reporter.on_progress,
                        region_chunks=rc,
                        stream_regions=False,
                    )

                _report_import_result(self, self.dimension, stats)
                _notify_selector(True, f"Imported '{stats['level_name']}' ({self.dimension})")
                return {"FINISHED"}
            except Exception as e:
                logger.exception("Failed importing Minecraft world save")
                self.report({"ERROR"}, f"Save import failed: {e}")
                _notify_selector(False, f"Save import failed: {e}")
                return {"CANCELLED"}
            finally:
                end_cache_task(task_token, task_guard)

        # Asynchronous non-blocking modal execution (UI mode) with asset guard
        try:
            task_token, task_guard = begin_cache_task(
                prefs,
                exclusive=False,
                reason=f"Importing {self.dimension}",
                cache_dir=asset_context.get("cache_dir"),
            )
        except Exception as e:
            self.report({"WARNING"}, str(e))
            _notify_selector(False, str(e))
            return {"CANCELLED"}

        target_kwargs: Dict[str, Any] = {
            "world_dir": path,
            "dimension": self.dimension,
            "min_block": min_c,
            "max_block": max_c,
            "prefs": prefs,
            "enable_ao": self.enable_ao,
            "mesh_fluids": self.mesh_fluids,
            "weld_mode": self.weld_mode,
            "origin_anchor": resolved_anchor,
            "enable_ctm": self.enable_ctm,
            "enable_animated_textures": self.enable_animated_textures,
            "smooth_biome_blend": getattr(self, "smooth_biome_blend", True),
            "enable_greedy_meshing": getattr(self, "enable_greedy_meshing", True),
            "model_db": mesh_context["model_db"],
            "atlas": mesh_context["atlas"],
            "biome_resolver": mesh_context["biome_resolver"],
            "colormaps": mesh_context.get("colormaps"),
            "ctm_solver": mesh_context["ctm_solver"] if self.enable_ctm else None,
            "num_threads": mesh_context["num_threads"],
            "skin_cache_dir": mesh_context.get("skin_cache_dir"),
            "cache_package_path": mesh_context.get("cache_package_path"),
            "resolve_prefs": False,
            "resolve_ctm": False,
            "force": force_import,
            "unknown_block_strategy": unknown_strat,
        }
        if rc >= 1:
            target_func = start_save_region_stream
            target_kwargs["region_chunks"] = rc
            target_kwargs["include_point_cloud"] = True
        else:
            target_func = load_and_mesh_minecraft_save

        task = AsyncTask(
            target=run_task_with_asset_guard,
            kwargs={
                "target_func": target_func,
                "target_kwargs": target_kwargs,
                "prefs": prefs,
                "task_title": f"Import {self.dimension}",
                "asset_context": asset_context,
            },
        )

        dim_label = self.dimension
        handed_off_to_stream = False

        def on_success(result_tuple):
            nonlocal handed_off_to_stream
            result, did_precompile = result_tuple
            if did_precompile:
                try:
                    reload_atlas_images(prefs)
                except Exception:
                    pass
            if rc >= 1:
                stream_task, meta, elapsed_ms = result

                def _on_stream_done(stream_stats: Dict[str, Any]) -> None:
                    err = stream_stats.get("error")
                    if err:
                        logger.error("Save region stream error for '%s': %s", dim_label, err)
                        _notify_selector(False, f"Import stream error: {err}")
                    else:
                        msg = (
                            f"Imported '{meta.get('level_name', '')}' ({dim_label}): "
                            f"{int(stream_stats.get('face_count', 0)):,} faces "
                            f"across {int(stream_stats.get('region_count', 0))} regions"
                        )
                        logger.info(msg)
                        _notify_selector(True, msg)

                obj, stats = apply_streamed_save_to_blender(
                    stream_task=stream_task,
                    meta=meta,
                    elapsed_ms=elapsed_ms,
                    world_dir=path,
                    dimension=dim_label,
                    min_block=min_c,
                    max_block=max_c,
                    context=context,
                    prefs=prefs,
                    origin_anchor=resolved_anchor,
                    enable_ao=self.enable_ao,
                    mesh_fluids=self.mesh_fluids,
                    weld_mode=self.weld_mode,
                    enable_ctm=self.enable_ctm,
                    enable_animated_textures=self.enable_animated_textures,
                    smooth_biome_blend=self.smooth_biome_blend,
                    enable_greedy_meshing=self.enable_greedy_meshing,
                    atlas=mesh_context.get("atlas"),
                    colormaps=mesh_context.get("colormaps"),
                    models=mesh_context.get("model_db"),
                    region_chunks=rc,
                    stream_regions=True,
                    on_complete=_on_stream_done,
                )
                if stats.get("streaming"):
                    handed_off_to_stream = True
                    self.report(
                        {"INFO"},
                        f"Streaming '{stats['level_name']}' ({dim_label}) across {stats['region_count']} regions...",
                    )
                else:
                    _report_import_result(self, dim_label, stats)
                    _notify_selector(True, f"Imported '{stats['level_name']}' ({dim_label})")
                return

            mesh_data, meta, storage, elapsed_ms = result
            obj, stats = apply_imported_save_to_blender(
                mesh_data=mesh_data,
                meta=meta,
                storage=storage,
                elapsed_ms=elapsed_ms,
                world_dir=path,
                dimension=dim_label,
                min_block=min_c,
                max_block=max_c,
                context=context,
                prefs=prefs,
                origin_anchor=resolved_anchor,
                enable_ao=self.enable_ao,
                mesh_fluids=self.mesh_fluids,
                weld_mode=self.weld_mode,
                enable_ctm=self.enable_ctm,
                enable_animated_textures=self.enable_animated_textures,
                smooth_biome_blend=self.smooth_biome_blend,
                enable_greedy_meshing=self.enable_greedy_meshing,
                atlas=mesh_context.get("atlas"),
                models=mesh_context.get("model_db"),
                region_chunks=rc,
            )
            _report_import_result(self, dim_label, stats)
            _notify_selector(True, f"Imported '{stats['level_name']}' ({dim_label})")

        def on_error(err):
            msg = f"Save import failed: {err}"
            self.report({"ERROR"}, msg)
            _notify_selector(False, msg)

        def on_cleanup():
            end_cache_task(task_token, task_guard)
            if not handed_off_to_stream:
                _notify_selector(False, "Import cancelled")

        reporter = BlenderProgressReporter(context=context, total=100, title=f"Import {self.dimension}")
        try:
            self._runner = ModalTaskRunner(
                operator=self,
                context=context,
                task=task,
                reporter=reporter,
                on_success=on_success,
                title=f"Import {self.dimension}",
            )
            self._runner.on_error = on_error
            self._runner.on_cleanup = on_cleanup
            return self._runner.start()
        except Exception as exc:
            end_cache_task(task_token, task_guard)
            _notify_selector(False, f"Import failed: {exc}")
            raise

    def modal(self, context, event):
        if self._runner is not None:
            return self._runner.modal(event)
        return {"FINISHED"}


OPERATOR_CLASSES = (
    MOZI_OT_import_minecraft_save,
)
