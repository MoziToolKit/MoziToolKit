"""
MoziToolKit Operator: Relink Local Minecraft Save Folder.

Allows relinking an imported Minecraft Save container to a local world folder,
validating the world root via Rust `resolve_world_directory()`, refreshing world
metadata, marking the container dirty for reload, and closing any orphaned 3D
Selector sessions bound to the old world folder.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

import bpy
from bpy.props import BoolProperty, StringProperty
from bpy_extras.io_utils import ImportHelper

from ...bridge.save import inspect_minecraft_save
from ...bridge.selector import close_selector_sessions_for_world
from ...utils.save import resolve_world_directory
from ...utils.system.save_registry import get_save_registry

from .properties import get_save_properties
from .utils import (
    collect_world_save_targets,
    ensure_unique_save_uuid,
    resolve_save_container,
)

logger = logging.getLogger("MoziToolKit.Operators.Save.Relink")


def _is_valid_world_root(path: Path) -> bool:
    return (
        path.is_dir()
        and (
            (path / "level.dat").is_file()
            or (path / "region").is_dir()
            or (path / "dimensions").is_dir()
        )
    )


class MOZI_OT_relink_save_folder(bpy.types.Operator, ImportHelper):
    """Relink an imported Save container to a local Minecraft world save folder"""

    bl_idname = "mozi.relink_save_folder"
    bl_label = "Relink Save Folder"
    bl_description = "Select the local Minecraft save directory for this world container"
    bl_options = {"REGISTER", "UNDO"}

    directory: StringProperty(
        name="World Folder",
        description="Select the Minecraft world save folder containing level.dat or region files",
        subtype="DIR_PATH",
    )  # type: ignore

    filter_folder: BoolProperty(
        default=True,
        options={"HIDDEN"},
    )  # type: ignore

    target_uuid: StringProperty(
        name="Save UUID",
        description="UUID of the save container to relink",
        default="",
        options={"HIDDEN"},
    )  # type: ignore

    @classmethod
    def poll(cls, context):
        if not context:
            return False
        active = getattr(context, "active_object", None)
        root, mesh, _ = resolve_save_container(active)
        target = root or mesh
        if not target or not hasattr(target, "get"):
            return False
        return bool(target.get("mozi_save_uuid") or target.get("mtk:container_id"))

    def invoke(self, context, event):
        if not self.target_uuid:
            active = getattr(context, "active_object", None)
            root, mesh, _ = resolve_save_container(active)
            target = root or mesh
            if target and hasattr(target, "get"):
                self.target_uuid = ensure_unique_save_uuid(target)
        return super().invoke(context, event)

    def execute(self, context):
        folder = self.directory or getattr(self, "filepath", "")
        if not folder:
            self.report({"ERROR"}, "Please select a valid folder.")
            return {"CANCELLED"}

        raw_path = Path(folder)
        if not raw_path.exists():
            self.report({"ERROR"}, f"Folder does not exist: {raw_path}")
            return {"CANCELLED"}

        resolved: Optional[Path] = None
        try:
            resolved = resolve_world_directory(raw_path)
        except Exception as exc:
            logger.debug("resolve_world_directory failed for %s: %s", raw_path, exc)

        if resolved is None:
            candidate = raw_path.parent if raw_path.is_file() else raw_path
            if not _is_valid_world_root(candidate) and candidate.name in ("region", "dimensions"):
                if _is_valid_world_root(candidate.parent):
                    candidate = candidate.parent
            resolved = candidate

        if not _is_valid_world_root(resolved):
            self.report(
                {"ERROR"},
                f"Selected folder is not a valid Minecraft save (missing level.dat, region/, or dimensions/): {resolved}",
            )
            return {"CANCELLED"}

        active = getattr(context, "active_object", None)
        root, mesh, _ = resolve_save_container(active)
        target = root or mesh
        save_uuid = self.target_uuid
        if target is not None and hasattr(target, "get"):
            unique_uid = ensure_unique_save_uuid(target)
            if not save_uuid or save_uuid != unique_uid:
                save_uuid = unique_uid or save_uuid

        if not save_uuid:
            self.report({"ERROR"}, "Could not determine save container UUID.")
            return {"CANCELLED"}

        registry = get_save_registry()
        old_world_dir = registry.get_world_dir(save_uuid)

        meta: Optional[dict] = None
        if (resolved / "level.dat").is_file():
            try:
                meta = inspect_minecraft_save(resolved)
            except Exception as exc:
                logger.debug("inspect_minecraft_save failed for %s: %s", resolved, exc)

        new_level_name = str(meta["level_name"]) if meta and meta.get("level_name") else resolved.name
        registry.relink_save(save_uuid, resolved, level_name=new_level_name)

        # Sync container metadata & mark dirty so the UI prompts the user to refresh geometry
        for obj in {o for o in (root, mesh) if o is not None and hasattr(o, "__setitem__")}:
            try:
                obj["mtk_world_name"] = new_level_name
                if meta:
                    if meta.get("version_name"):
                        obj["mtk_mc_version"] = str(meta["version_name"])
                    if "data_version" in meta:
                        obj["mtk_data_version"] = int(meta["data_version"])
                    if meta.get("spawn") is not None:
                        obj["mtk_spawn_point"] = list(meta["spawn"])
            except Exception as exc:
                logger.debug("Failed updating relinked metadata on %s: %s", getattr(obj, "name", ""), exc)

        if target is not None:
            props = get_save_properties(target)
            if props is not None:
                props.is_dirty = True

        # Close any orphaned 3D Selector session bound to the previous world folder
        if old_world_dir is not None:
            try:
                if old_world_dir.resolve() != resolved.resolve():
                    if not collect_world_save_targets(old_world_dir):
                        close_selector_sessions_for_world(old_world_dir)
            except Exception as exc:
                logger.debug("Failed checking orphaned selector session for %s: %s", old_world_dir, exc)

        self.report(
            {"INFO"},
            f"Relinked world folder to '{new_level_name}' ({resolved.name}). Click Refresh Model to reload geometry.",
        )
        return {"FINISHED"}


OPERATOR_CLASSES = (
    MOZI_OT_relink_save_folder,
)
