"""
Blender operators for managing resource packs, mod JARs, and Minecraft instances in Addon Preferences.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any
import bpy
from bpy.props import EnumProperty, StringProperty

from ...ui.preferences_utils import _safe_get_prefs, refresh_ui_and_menus
from ...utils.config import get_config_manager
from ...utils.pack_detect import TYPE_SOURCE_AUTO
from ...utils.assets.instance_scan import (
    _CACHED_DISCOVERED_INSTANCES,
    _CUSTOM_DIRECTORIES,
    add_custom_directory,
    load_persisted_custom_directories,
    remove_custom_directory,
    schedule_background_instance_scan,
    set_is_updating_instance,
    set_last_applied_instance_id,
)
from ...utils.assets.pack_probe import (
    _set_is_probing,
    _timers_available,
    probe_entry_now,
)
from ...utils.assets.pack_order import reorder_resource_packs_by_tier


def _check_pack_edit_allowed(context) -> tuple[bool, str]:
    """Blocks pack stack / instance edits while cache is locked by Live Sync, meshing, or precompile."""
    prefs = _get_ui_delegate("_safe_get_prefs", _safe_get_prefs)(context)
    if prefs is None:
        return True, ""
    try:
        from ...utils.assets import is_cache_write_blocked

        blocked, reason = is_cache_write_blocked(prefs)
        if blocked:
            return False, reason
    except Exception:
        pass
    return True, ""


def _set_poll_denied(cls, reason: str) -> bool:
    if hasattr(cls, "poll_message_set") and reason:
        cls.poll_message_set(reason)
    return False


def _get_ui_delegate(name: str, default: Any) -> Any:
    from ...bridge.prefs import resolve_extension_module

    mod = resolve_extension_module("ui.preferences_packs")
    if mod is not None:
        val = getattr(mod, name, None)
        if val is not None:
            return val
    return default


class MOZI_OT_pack_add(bpy.types.Operator):
    """Add a new resource pack or Minecraft/Mod JAR entry to the fallback stack"""

    bl_idname = "mozi.pack_add"
    bl_label = "Add Pack or JAR"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        allowed, reason = _check_pack_edit_allowed(context)
        return True if allowed else _set_poll_denied(cls, reason)

    def execute(self, context):
        allowed, reason = _check_pack_edit_allowed(context)
        if not allowed:
            self.report({"WARNING"}, reason)
            return {"CANCELLED"}
        prefs = _get_ui_delegate("_safe_get_prefs", _safe_get_prefs)(context)
        if prefs is None:
            return {"CANCELLED"}
        if not getattr(prefs, "is_initialized", False):
            _get_ui_delegate("get_config_manager", get_config_manager)().sync_to_preferences(prefs)

        _set_is_probing(True)
        try:
            coll = prefs.resource_packs
            elem = coll.add()
            elem.name = f"Resource Pack #{len(coll)}"
            elem.enabled = True
            elem.pack_type = "RESOURCE_PACK"
            if hasattr(elem, "pack_type_source"):
                elem.pack_type_source = TYPE_SOURCE_AUTO
            if hasattr(elem, "detected_kind"):
                elem.detected_kind = ""
            # New packs enter at the very top of the stack (highest resolution priority),
            # matching Minecraft's "newly added pack overrides everything below it" model.
            if len(coll) > 1:
                coll.move(len(coll) - 1, 0)
        finally:
            _set_is_probing(False)
        reorder_resource_packs_by_tier(prefs)
        prefs.resource_packs_index = 0

        _get_ui_delegate("get_config_manager", get_config_manager)().sync_from_preferences(prefs)
        _get_ui_delegate("refresh_ui_and_menus", refresh_ui_and_menus)(context)
        return {"FINISHED"}


class MOZI_OT_pack_remove(bpy.types.Operator):
    """Remove selected pack from the fallback stack"""

    bl_idname = "mozi.pack_remove"
    bl_label = "Remove Pack or JAR"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        allowed, reason = _check_pack_edit_allowed(context)
        return True if allowed else _set_poll_denied(cls, reason)

    def execute(self, context):
        allowed, reason = _check_pack_edit_allowed(context)
        if not allowed:
            self.report({"WARNING"}, reason)
            return {"CANCELLED"}
        prefs = _get_ui_delegate("_safe_get_prefs", _safe_get_prefs)(context)
        if prefs is None:
            return {"CANCELLED"}
        idx = prefs.resource_packs_index
        if 0 <= idx < len(prefs.resource_packs):
            prefs.resource_packs.remove(idx)
            reorder_resource_packs_by_tier(prefs)
            prefs.resource_packs_index = max(0, min(idx, len(prefs.resource_packs) - 1))
            _get_ui_delegate("get_config_manager", get_config_manager)().sync_from_preferences(prefs)
            _get_ui_delegate("refresh_ui_and_menus", refresh_ui_and_menus)(context)
        return {"FINISHED"}


class MOZI_OT_pack_move(bpy.types.Operator):
    """Move selected pack up or down to adjust resolution priority within its tier"""

    bl_idname = "mozi.pack_move"
    bl_label = "Move Pack Priority"
    bl_options = {"REGISTER", "UNDO"}

    direction: EnumProperty(
        items=[("UP", "Up", "Increase Priority"), ("DOWN", "Down", "Decrease Priority")],
        default="UP",
    )

    @classmethod
    def poll(cls, context):
        allowed, reason = _check_pack_edit_allowed(context)
        return True if allowed else _set_poll_denied(cls, reason)

    def execute(self, context):
        allowed, reason = _check_pack_edit_allowed(context)
        if not allowed:
            self.report({"WARNING"}, reason)
            return {"CANCELLED"}
        prefs = _get_ui_delegate("_safe_get_prefs", _safe_get_prefs)(context)
        if prefs is None:
            return {"CANCELLED"}
        idx = prefs.resource_packs_index
        if not (0 <= idx < len(prefs.resource_packs)):
            return {"CANCELLED"}

        curr_item = prefs.resource_packs[idx]
        curr_tier = curr_item.pack_type

        if self.direction == "UP" and idx > 0:
            target_item = prefs.resource_packs[idx - 1]
            if target_item.pack_type != curr_tier:
                self.report({'INFO'}, f"Cannot move {curr_tier.replace('_', ' ').title()} above {target_item.pack_type.replace('_', ' ').title()} tier.")
                return {"CANCELLED"}
            prefs.resource_packs.move(idx, idx - 1)
            prefs.resource_packs_index = idx - 1
            _get_ui_delegate("get_config_manager", get_config_manager)().sync_from_preferences(prefs)
            _get_ui_delegate("refresh_ui_and_menus", refresh_ui_and_menus)(context)
        elif self.direction == "DOWN" and idx < len(prefs.resource_packs) - 1:
            target_item = prefs.resource_packs[idx + 1]
            if target_item.pack_type != curr_tier:
                self.report({'INFO'}, f"Cannot move {curr_tier.replace('_', ' ').title()} below {target_item.pack_type.replace('_', ' ').title()} tier.")
                return {"CANCELLED"}
            prefs.resource_packs.move(idx, idx + 1)
            prefs.resource_packs_index = idx + 1
            _get_ui_delegate("get_config_manager", get_config_manager)().sync_from_preferences(prefs)
            _get_ui_delegate("refresh_ui_and_menus", refresh_ui_and_menus)(context)
        return {"FINISHED"}


class MOZI_OT_pack_detect(bpy.types.Operator):
    """Re-scan this archive and let MoziToolKit classify its pack type from its contents"""

    bl_idname = "mozi.pack_detect"
    bl_label = "Re-detect Pack Type"
    bl_description = "Inspect the selected .jar/.zip/folder content and choose its pack type automatically"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        allowed, reason = _check_pack_edit_allowed(context)
        return True if allowed else _set_poll_denied(cls, reason)

    def execute(self, context):
        allowed, reason = _check_pack_edit_allowed(context)
        if not allowed:
            self.report({"WARNING"}, reason)
            return {"CANCELLED"}
        prefs = _get_ui_delegate("_safe_get_prefs", _safe_get_prefs)(context)
        if prefs is None:
            return {"CANCELLED"}
        idx = prefs.resource_packs_index
        if not (0 <= idx < len(prefs.resource_packs)):
            return {"CANCELLED"}

        item = prefs.resource_packs[idx]
        raw = (item.path or "").strip()
        if not raw or not Path(raw).exists():
            self.report({'ERROR'}, "Select an existing .jar/.zip archive or pack folder first")
            return {"CANCELLED"}

        _set_is_probing(True)
        try:
            if hasattr(item, "pack_type_source"):
                item.pack_type_source = TYPE_SOURCE_AUTO
        finally:
            _set_is_probing(False)

        probe = probe_entry_now(item)

        reorder_resource_packs_by_tier(prefs)
        _get_ui_delegate("get_config_manager", get_config_manager)().sync_from_preferences(prefs)
        _get_ui_delegate("refresh_ui_and_menus", refresh_ui_and_menus)(context)

        if probe is None:
            self.report({'WARNING'}, "Detection did not run")
            return {"CANCELLED"}
        if not probe.is_known:
            self.report({'WARNING'}, f"Could not identify this archive ({probe.error or 'no signature matched'})")
            return {"FINISHED"}
        self.report({'INFO'}, f"Detected {probe.label()} ({probe.confidence * 100:.0f}% confidence)")
        return {"FINISHED"}


class MOZI_OT_scan_instances(bpy.types.Operator):
    """Scan local launchers for Minecraft game instances"""

    bl_idname = "mozi.scan_instances"
    bl_label = "Scan Local Instances"
    bl_description = "Scan system directories for Official, Prism, Modrinth, and CurseForge game instances"
    bl_options = {"REGISTER"}

    @classmethod
    def poll(cls, context):
        allowed, reason = _check_pack_edit_allowed(context)
        return True if allowed else _set_poll_denied(cls, reason)

    def execute(self, context):
        global _CACHED_DISCOVERED_INSTANCES
        allowed, reason = _check_pack_edit_allowed(context)
        if not allowed:
            self.report({"WARNING"}, reason)
            return {"CANCELLED"}
        if _timers_available():
            schedule_background_instance_scan(force=True)
            self.report({'INFO'}, "Scanning local Minecraft instances in background...")
            _get_ui_delegate("refresh_ui_and_menus", refresh_ui_and_menus)(context)
            return {'FINISHED'}

        from ...utils.launcher_scan import scan_all_instances
        try:
            custom_dirs = load_persisted_custom_directories()
            scanned = scan_all_instances(custom_dirs)
            _CACHED_DISCOVERED_INSTANCES.clear()
            _CACHED_DISCOVERED_INSTANCES.extend(scanned)
            self.report({'INFO'}, f"Discovered {len(_CACHED_DISCOVERED_INSTANCES)} game instances")
        except Exception as e:
            self.report({'ERROR'}, f"Failed scanning instances: {e}")
            return {'CANCELLED'}
        _get_ui_delegate("refresh_ui_and_menus", refresh_ui_and_menus)(context)
        return {'FINISHED'}


class MOZI_OT_pick_custom_instance_dir(bpy.types.Operator):
    """Pick a custom game directory (e.g. HMCL or portable folder)"""

    bl_idname = "mozi.pick_custom_instance_dir"
    bl_label = "Add Custom Game Folder"
    bl_description = "Pick an external or portable Minecraft game directory to discover its instances"
    bl_options = {"REGISTER"}

    directory: StringProperty(
        name="Game Directory",
        subtype="DIR_PATH",
        description="Select a folder containing .minecraft, versions/, or instance.cfg",
    )

    @classmethod
    def poll(cls, context):
        allowed, reason = _check_pack_edit_allowed(context)
        return True if allowed else _set_poll_denied(cls, reason)

    def invoke(self, context, event):
        allowed, reason = _check_pack_edit_allowed(context)
        if not allowed:
            self.report({"WARNING"}, reason)
            return {"CANCELLED"}
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        allowed, reason = _check_pack_edit_allowed(context)
        if not allowed:
            self.report({"WARNING"}, reason)
            return {"CANCELLED"}
        if not self.directory or not Path(self.directory).is_dir():
            self.report({'WARNING'}, "Please select a valid directory")
            return {'CANCELLED'}

        target = Path(self.directory).expanduser().resolve()

        from ...utils.launcher_scan import matches_launcher_filter, scan_custom_directory

        found = scan_custom_directory(target)
        if not found:
            self.report({'WARNING'}, f"No valid Minecraft instances found in '{target.name}'")
            return {'CANCELLED'}

        add_custom_directory(target)

        for inst in found:
            existing_idx = next(
                (idx for idx, cur in enumerate(_CACHED_DISCOVERED_INSTANCES) if cur.instance_id == inst.instance_id),
                None,
            )
            if existing_idx is None:
                _CACHED_DISCOVERED_INSTANCES.append(inst)
            elif getattr(_CACHED_DISCOVERED_INSTANCES[existing_idx], "custom_source_dir", None) is not None:
                _CACHED_DISCOVERED_INSTANCES[existing_idx] = inst

        prefs = _get_ui_delegate("_safe_get_prefs", _safe_get_prefs)(context)
        if prefs is not None and found:
            try:
                first = found[0]
                curr_filter = getattr(prefs, "detected_instances_launcher_filter", "ALL")
                if hasattr(prefs, "detected_instances_launcher_filter") and not matches_launcher_filter(
                    first.launcher_kind,
                    curr_filter,
                    is_custom=getattr(first, "is_custom_added", False),
                ):
                    set_is_updating_instance(True)
                    try:
                        prefs.detected_instances_launcher_filter = "CUSTOM"
                    finally:
                        set_is_updating_instance(False)

                from ...utils.launcher_scan import apply_instance_to_preferences
                apply_instance_to_preferences(first, prefs)
                try:
                    from ...utils.assets.guard import invalidate_guard_cache
                    invalidate_guard_cache()
                except Exception:
                    pass
            except Exception:
                pass

        self.report({'INFO'}, f"Added {len(found)} instance(s) from '{target.name}'")
        _get_ui_delegate("refresh_ui_and_menus", refresh_ui_and_menus)(context)
        return {'FINISHED'}


def _resolve_selected_instance(prefs: Any) -> Any:
    if prefs is None:
        return None
    target_id = getattr(prefs, "detected_instance_id", "NONE")
    if target_id in ("NONE", "SCANNING") or not _CACHED_DISCOVERED_INSTANCES:
        return None
    return next((i for i in _CACHED_DISCOVERED_INSTANCES if i.instance_id == target_id), None)


class MOZI_OT_remove_custom_instance_dir(bpy.types.Operator):
    """Remove the manually added custom game directory associated with the selected instance"""

    bl_idname = "mozi.remove_custom_instance_dir"
    bl_label = "Remove Custom Game Folder"
    bl_description = "Remove this manually added custom game directory (auto-detected launcher instances cannot be removed)"
    bl_options = {"REGISTER"}

    @classmethod
    def poll(cls, context):
        allowed, reason = _check_pack_edit_allowed(context)
        if not allowed:
            return _set_poll_denied(cls, reason)
        prefs = _get_ui_delegate("_safe_get_prefs", _safe_get_prefs)(context)
        curr_inst = _resolve_selected_instance(prefs)
        return bool(curr_inst is not None and getattr(curr_inst, "is_custom_added", False))

    def execute(self, context):
        allowed, reason = _check_pack_edit_allowed(context)
        if not allowed:
            self.report({"WARNING"}, reason)
            return {"CANCELLED"}
        prefs = _get_ui_delegate("_safe_get_prefs", _safe_get_prefs)(context)
        curr_inst = _resolve_selected_instance(prefs)
        if curr_inst is None or not getattr(curr_inst, "is_custom_added", False):
            self.report({'WARNING'}, "Only manually added custom instances can be removed.")
            return {'CANCELLED'}

        source_dir = getattr(curr_inst, "custom_source_dir", None)
        if source_dir is None:
            return {'CANCELLED'}

        try:
            source_resolved = str(Path(source_dir).expanduser().resolve())
        except OSError:
            source_resolved = str(source_dir)

        remove_custom_directory(source_dir)

        kept = []
        removed_count = 0
        for inst in _CACHED_DISCOVERED_INSTANCES:
            inst_src = getattr(inst, "custom_source_dir", None)
            if inst_src is not None:
                try:
                    inst_src_resolved = str(Path(inst_src).expanduser().resolve())
                except OSError:
                    inst_src_resolved = str(inst_src)
                if inst_src_resolved == source_resolved:
                    removed_count += 1
                    continue
            kept.append(inst)

        _CACHED_DISCOVERED_INSTANCES.clear()
        _CACHED_DISCOVERED_INSTANCES.extend(kept)

        if prefs is not None:
            from ...utils.launcher_scan import (
                apply_instance_to_preferences,
                find_latest_vanilla_instance,
                matches_launcher_filter,
            )

            launcher_filter = getattr(prefs, "detected_instances_launcher_filter", "ALL")
            matching = [
                i for i in _CACHED_DISCOVERED_INSTANCES
                if matches_launcher_filter(
                    i.launcher_kind,
                    launcher_filter,
                    is_custom=getattr(i, "is_custom_added", False),
                )
            ]
            fallback = find_latest_vanilla_instance(matching) or (matching[0] if matching else None)
            if fallback is not None:
                apply_instance_to_preferences(fallback, prefs)
            else:
                set_is_updating_instance(True)
                try:
                    if hasattr(prefs, "detected_instance_id"):
                        prefs.detected_instance_id = "NONE"
                except Exception:
                    pass
                finally:
                    set_is_updating_instance(False)
                set_last_applied_instance_id("NONE")

            try:
                from ...utils.assets.guard import invalidate_guard_cache
                invalidate_guard_cache()
            except Exception:
                pass

        self.report({'INFO'}, f"Removed custom folder '{Path(source_dir).name}' ({removed_count} instance(s))")
        _get_ui_delegate("refresh_ui_and_menus", refresh_ui_and_menus)(context)
        return {'FINISHED'}


OPERATORS_PREFERENCES_PACKS = [
    MOZI_OT_pack_add,
    MOZI_OT_pack_remove,
    MOZI_OT_pack_move,
    MOZI_OT_pack_detect,
    MOZI_OT_scan_instances,
    MOZI_OT_pick_custom_instance_dir,
    MOZI_OT_remove_custom_instance_dir,
]
