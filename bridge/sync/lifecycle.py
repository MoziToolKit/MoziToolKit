"""
MoziToolKit Live Sync Session Lifecycle & Configuration.

Handles MesherConfig assembly, session instantiation, handshake dispatch,
and hot-reloading on asset cache modifications.
"""

from __future__ import annotations

import logging
import sys
from typing import Any, Dict, Optional, Tuple

from ..meshing_options import MESHING_OPTION_KEYS, parse_region_chunks, resolve_meshing_options
from ..network import ONLINE_ACCESS_DENIED_MESSAGE, is_online_access_allowed
from ..world.mesher import build_mesher_config

logger = logging.getLogger("MoziToolKit.Bridge.Sync.Lifecycle")


def _get_sync_mod():
    """Dynamically retrieves the active bridge.sync module to support extension namespaces and test patches."""
    from ..prefs import resolve_extension_module

    return resolve_extension_module("bridge.sync")


class SyncLifecycleMixin:
    """Mixin implementing connection lifecycle, startup, and hot-reload for SyncBridgeSession."""

    def _prepare_config(
        self,
        url: str,
        model_db: Optional[Any],
        atlas: Optional[Any],
        enable_ao: Optional[bool],
        mesh_fluids: Optional[bool],
        biome_resolver: Optional[Any],
        custom_aliases: Optional[Any] = None,
        num_threads: Optional[int] = None,
        auth_token: Optional[str] = None,
        enable_animated_textures: Optional[bool] = None,
        colormaps: Optional[Any] = None,
        smooth_biome_blend: Optional[bool] = None,
        prefs: Optional[Any] = None,
        weld_mode: Optional[str] = None,
        origin_mode: Optional[str] = None,
        origin_anchor: Optional[Tuple[float, float, float]] = None,
        enable_ctm: Optional[bool] = None,
        enable_greedy_meshing: Optional[bool] = None,
        unknown_block_strategy: Optional[str] = None,
        region_chunks: Optional[Any] = None,
    ) -> Tuple[Optional[Any], Optional[str], Optional[Any]]:
        sync_mod = _get_sync_mod()
        if sync_mod is not None:
            mtk = sync_mod.get_libmtk()
            get_cache_fingerprint = sync_mod.get_cache_fingerprint
            get_cache_timestamp = sync_mod.get_cache_timestamp
            get_configured_ctm_solver = getattr(sync_mod, "get_configured_ctm_solver", None)
        else:
            from ..engine import get_libmtk
            from ..assets import get_cache_fingerprint, get_cache_timestamp, get_configured_ctm_solver
            mtk = get_libmtk()

        if mtk is None:
            self._last_error = "Native libmtk_py core is not available."
            logger.error("Cannot start Live Sync: native libmtk_py core is not available.")
            return None, None, None

        self.stop()
        self._last_error = ""

        try:
            from ..assets.cache import acquire_cache_lock

            self._cache_lock = acquire_cache_lock(
                prefs=prefs,
                exclusive=False,
                reason="Live Sync is active",
            )
        except Exception as e:
            self._last_error = str(e)
            logger.warning("Cannot acquire asset cache lock for Live Sync: %s", e)
            return None, None, None

        # The Yefira config parser trims auth tokens (RFC v3.1 §4.1).
        clean_token = (auth_token or "").strip() or None

        if prefs is None:
            try:
                from ..prefs import get_prefs
                prefs = get_prefs()
            except Exception:
                prefs = None

        resolved_opts = resolve_meshing_options(
            explicit={
                "enable_ao": enable_ao,
                "mesh_fluids": mesh_fluids,
                "weld_mode": weld_mode,
                "region_chunks": region_chunks,
                "origin_mode": origin_mode,
                "enable_ctm": enable_ctm,
                "enable_animated_textures": enable_animated_textures,
                "smooth_biome_blend": smooth_biome_blend,
                "enable_greedy_meshing": enable_greedy_meshing,
            },
            prefs=prefs,
            log=logger,
        )
        from ..meshing_options import resolve_origin_anchor_for_bounds

        if origin_mode is not None:
            effective_anchor = resolve_origin_anchor_for_bounds(
                origin_mode,
                origin_anchor if origin_anchor is not None else resolved_opts.get("origin_anchor", (0.0, 0.0, 0.0)),
                bounds=None,
            )
        elif origin_anchor is not None:
            effective_anchor = origin_anchor
        else:
            effective_anchor = resolve_origin_anchor_for_bounds(
                resolved_opts.get("origin_mode", "bottom_center"),
                resolved_opts.get("origin_anchor", (0.0, 0.0, 0.0)),
                bounds=None,
            )

        if num_threads is None and prefs is not None:
            raw_threads = getattr(prefs, "thread_count", 0)
            num_threads = (
                raw_threads
                if isinstance(raw_threads, int) and not isinstance(raw_threads, bool) and raw_threads > 0
                else None
            )

        if unknown_block_strategy is None:
            unknown_block_strategy = (
                getattr(prefs, "unknown_block_strategy", "FALLBACK_CUBE")
                if prefs is not None
                else None
            )

        self._model_db = model_db
        self._atlas = atlas
        self._biome_resolver = biome_resolver
        self._custom_aliases = custom_aliases
        self._config_params = {
            **resolved_opts,
            "_effective_origin_anchor": effective_anchor,
            "num_threads": num_threads,
            "unknown_block_strategy": unknown_block_strategy,
        }
        self._cached_manifest_fingerprint = get_cache_fingerprint(prefs)
        self._cached_manifest_timestamp = get_cache_timestamp(prefs)
        self._current_url = url

        ctm_solver = (
            get_configured_ctm_solver(prefs)
            if (resolved_opts["enable_ctm"] and get_configured_ctm_solver is not None)
            else None
        )
        self._colormaps = colormaps

        config = build_mesher_config(
            mtk,
            enable_ao=resolved_opts["enable_ao"],
            mesh_fluids=resolved_opts["mesh_fluids"],
            z_up=True,
            origin_anchor=effective_anchor,
            weld_mode=resolved_opts["weld_mode"],
            num_threads=num_threads,
            atlas=atlas,
            biome_resolver=biome_resolver,
            ctm_solver=ctm_solver,
            colormaps=colormaps,
            custom_aliases=custom_aliases,
            enable_animated_textures=resolved_opts["enable_animated_textures"],
            smooth_biome_blend=resolved_opts["smooth_biome_blend"],
            enable_greedy_meshing=resolved_opts["enable_greedy_meshing"],
            unknown_block_strategy=unknown_block_strategy,
        )
        return config, clean_token, mtk

    def update_meshing_config(self, options: Dict[str, Any], prefs: Optional[Any] = None) -> bool:
        """Hot-reloads the active LiveSyncSession MesherConfig when meshing options change."""
        if self._session is None:
            return False

        sync_mod = _get_sync_mod()
        if sync_mod is not None:
            mtk = sync_mod.get_libmtk()
            get_configured_ctm_solver = getattr(sync_mod, "get_configured_ctm_solver", None)
        else:
            from ..engine import get_libmtk
            from ..assets import get_configured_ctm_solver
            mtk = get_libmtk()

        if mtk is None:
            return False

        resolved = resolve_meshing_options(
            explicit=options,
            prefs=prefs,
            log=logger,
        )
        unknown_strategy = options.get("unknown_block_strategy")
        if unknown_strategy is None and prefs is not None:
            unknown_strategy = getattr(prefs, "unknown_block_strategy", None)
        if unknown_strategy is None:
            unknown_strategy = self._config_params.get("unknown_block_strategy", "FALLBACK_CUBE")

        effective_anchor = options.get("origin_anchor_override")
        if effective_anchor is None:
            effective_anchor = self._config_params.get("_effective_origin_anchor")
        if effective_anchor is None and self._session is not None and hasattr(self._session, "origin_anchor"):
            effective_anchor = self._session.origin_anchor

        changed = any(
            self._config_params.get(k) != resolved[k]
            for k in MESHING_OPTION_KEYS
            if k not in ("origin_mode", "origin_anchor")
        ) or (
            self._config_params.get("unknown_block_strategy") != unknown_strategy
        ) or (
            options.get("origin_anchor_override") is not None
            and self._config_params.get("_effective_origin_anchor") != effective_anchor
        )
        if not changed:
            return False

        num_threads = self._config_params.get("num_threads")
        self._config_params.update(resolved)
        self._config_params["_effective_origin_anchor"] = effective_anchor
        self._config_params["unknown_block_strategy"] = unknown_strategy
        ctm_solver = (
            get_configured_ctm_solver(prefs)
            if (resolved["enable_ctm"] and get_configured_ctm_solver is not None)
            else None
        )
        try:
            new_config = build_mesher_config(
                mtk,
                enable_ao=resolved["enable_ao"],
                mesh_fluids=resolved["mesh_fluids"],
                z_up=True,
                origin_anchor=effective_anchor,
                weld_mode=resolved["weld_mode"],
                num_threads=num_threads,
                atlas=self._atlas,
                biome_resolver=self._biome_resolver,
                ctm_solver=ctm_solver,
                colormaps=self._colormaps,
                custom_aliases=self._custom_aliases,
                enable_animated_textures=resolved["enable_animated_textures"],
                smooth_biome_blend=resolved["smooth_biome_blend"],
                enable_greedy_meshing=resolved["enable_greedy_meshing"],
                unknown_block_strategy=unknown_strategy,
            )
            self._session.hot_reload(new_config, self._model_db)
            rc = parse_region_chunks(resolved.get("region_chunks", "4"), default=0)
            self.set_region_chunks(rc)
            return True
        except Exception as e:
            logger.warning("Failed hot-reloading Live Sync meshing config: %s", e)
            return False

    def start(
        self,
        url: str = "ws://127.0.0.1:21924",
        auto_reconnect: bool = True,
        max_reconnect_attempts: int = 5,
        model_db: Optional[Any] = None,
        atlas: Optional[Any] = None,
        enable_ao: Optional[bool] = None,
        mesh_fluids: Optional[bool] = None,
        biome_resolver: Optional[Any] = None,
        custom_aliases: Optional[Any] = None,
        num_threads: Optional[int] = None,
        auth_token: Optional[str] = None,
        enable_animated_textures: Optional[bool] = None,
        colormaps: Optional[Any] = None,
        smooth_biome_blend: Optional[bool] = None,
        prefs: Optional[Any] = None,
        weld_mode: Optional[str] = None,
        origin_mode: Optional[str] = None,
        origin_anchor: Optional[Tuple[float, float, float]] = None,
        enable_ctm: Optional[bool] = None,
        enable_greedy_meshing: Optional[bool] = None,
        region_chunks: Optional[Any] = None,
    ) -> bool:
        """Starts the background LiveSync client thread connecting to `url` (`ws://` or `ipc://`)."""
        is_ipc = isinstance(url, str) and url.strip().lower().startswith("ipc://")
        if not is_ipc and not is_online_access_allowed():
            self._last_error = ONLINE_ACCESS_DENIED_MESSAGE
            logger.warning("Refused LiveSync start: %s", ONLINE_ACCESS_DENIED_MESSAGE)
            return False

        config, clean_token, mtk = self._prepare_config(
            url=url,
            model_db=model_db,
            atlas=atlas,
            enable_ao=enable_ao,
            mesh_fluids=mesh_fluids,
            biome_resolver=biome_resolver,
            custom_aliases=custom_aliases,
            num_threads=num_threads,
            auth_token=auth_token,
            enable_animated_textures=enable_animated_textures,
            colormaps=colormaps,
            smooth_biome_blend=smooth_biome_blend,
            prefs=prefs,
            weld_mode=weld_mode,
            origin_mode=origin_mode,
            origin_anchor=origin_anchor,
            enable_ctm=enable_ctm,
            enable_greedy_meshing=enable_greedy_meshing,
            region_chunks=region_chunks,
        )
        if config is None or mtk is None:
            return False

        try:
            def _start_native(session: Any) -> None:
                if clean_token:
                    session.start(url, auto_reconnect, max_reconnect_attempts, auth_token=clean_token)
                else:
                    session.start(url, auto_reconnect, max_reconnect_attempts)

            if self._session is not None:
                try:
                    self._session.hot_reload(config, model_db)
                    rc = parse_region_chunks(
                        region_chunks if region_chunks is not None else self._config_params.get("region_chunks", "4"),
                        default=0,
                    )
                    self.set_region_chunks(rc)
                    if self._skin_cache_dir:
                        try:
                            self._session.set_skin_cache_dir(self._skin_cache_dir)
                        except Exception as e:
                            logger.debug("Failed setting skin cache dir on hot reload: %s", e)
                    _start_native(self._session)
                    self._is_active = True
                    self._is_connected = False
                    self._connection_status = "CONNECTING..."
                    logger.info("Reused existing LiveSyncSession connecting to %s", url)
                    return True
                except Exception as e:
                    logger.debug("Failed reusing existing session, creating new: %s", e)
                    self._session = None

            self._session = mtk.LiveSyncSession(
                config=config,
                model_db=model_db,
            )
            rc = parse_region_chunks(
                region_chunks if region_chunks is not None else self._config_params.get("region_chunks", "4"),
                default=0,
            )
            self.set_region_chunks(rc)
            if self._skin_cache_dir:
                try:
                    self._session.set_skin_cache_dir(self._skin_cache_dir)
                except Exception as e:
                    logger.debug("Failed setting skin cache dir on new session: %s", e)

            _start_native(self._session)
            self._is_active = True
            self._is_connected = False
            self._connection_status = "CONNECTING..."
            logger.info("LiveSyncSession started connecting to %s", url)
            return True
        except Exception as e:
            self._last_error = str(e)
            logger.error("Failed to start LiveSyncSession: %s", e)
            self._session = None
            self._is_active = False
            self._is_connected = False
            self._connection_status = "DISCONNECTED"
            self._release_cache_lock()
            return False

    def start_with_cache(
        self,
        url: str = "ws://127.0.0.1:21924",
        auto_reconnect: bool = True,
        max_reconnect_attempts: int = 5,
        server_uuid: str = "",
        epoch: int = 0,
        sequence: int = 0,
        min_pos: tuple[int, int, int] = (0, 0, 0),
        size: tuple[int, int, int] = (0, 0, 0),
        state_hash: int = 0,
        dimension: str = "minecraft:overworld",
        point_cloud: Optional[Any] = None,
        model_db: Optional[Any] = None,
        atlas: Optional[Any] = None,
        enable_ao: Optional[bool] = None,
        mesh_fluids: Optional[bool] = None,
        biome_resolver: Optional[Any] = None,
        custom_aliases: Optional[Any] = None,
        num_threads: Optional[int] = None,
        auth_token: Optional[str] = None,
        enable_animated_textures: Optional[bool] = None,
        colormaps: Optional[Any] = None,
        smooth_biome_blend: Optional[bool] = None,
        prefs: Optional[Any] = None,
        weld_mode: Optional[str] = None,
        origin_mode: Optional[str] = None,
        origin_anchor: Optional[Tuple[float, float, float]] = None,
        enable_ctm: Optional[bool] = None,
        enable_greedy_meshing: Optional[bool] = None,
        region_chunks: Optional[Any] = None,
    ) -> bool:
        """
        Starts the LiveSync client using cached handshake parameters for 0ms zero-rebuild reconnect.
        Restores VoxelStorage from `point_cloud` if provided.
        """
        is_ipc = isinstance(url, str) and url.strip().lower().startswith("ipc://")
        if not is_ipc and not is_online_access_allowed():
            self._last_error = ONLINE_ACCESS_DENIED_MESSAGE
            logger.warning("Refused LiveSync cached start: %s", ONLINE_ACCESS_DENIED_MESSAGE)
            return False

        config, clean_token, mtk = self._prepare_config(
            url=url,
            model_db=model_db,
            atlas=atlas,
            enable_ao=enable_ao,
            mesh_fluids=mesh_fluids,
            biome_resolver=biome_resolver,
            custom_aliases=custom_aliases,
            num_threads=num_threads,
            auth_token=auth_token,
            enable_animated_textures=enable_animated_textures,
            colormaps=colormaps,
            smooth_biome_blend=smooth_biome_blend,
            prefs=prefs,
            weld_mode=weld_mode,
            origin_mode=origin_mode,
            origin_anchor=origin_anchor,
            enable_ctm=enable_ctm,
            enable_greedy_meshing=enable_greedy_meshing,
            region_chunks=region_chunks,
        )
        if config is None or mtk is None:
            return False

        try:
            def _start_cached_native(session: Any) -> None:
                if point_cloud is not None:
                    session.load_from_point_cloud(point_cloud)
                session.start_with_cache(
                    url=url,
                    auto_reconnect=auto_reconnect,
                    max_reconnect_attempts=max_reconnect_attempts,
                    server_uuid=server_uuid,
                    epoch=epoch,
                    sequence=sequence,
                    min_pos=min_pos,
                    size=size,
                    state_hash=state_hash,
                    dimension=dimension,
                    auth_token=clean_token,
                )

            if self._session is not None:
                try:
                    self._session.hot_reload(config, model_db)
                    rc = parse_region_chunks(
                        region_chunks if region_chunks is not None else self._config_params.get("region_chunks", "4"),
                        default=0,
                    )
                    self.set_region_chunks(rc)
                    if self._skin_cache_dir:
                        try:
                            self._session.set_skin_cache_dir(self._skin_cache_dir)
                        except Exception as e:
                            logger.debug("Failed setting skin cache dir on hot reload: %s", e)
                    _start_cached_native(self._session)
                    self._is_active = True
                    self._is_connected = False
                    self._connection_status = "CONNECTING..."
                    logger.info("Reused existing LiveSyncSession connecting with cache to %s", url)
                    return True
                except Exception as e:
                    logger.debug("Failed reusing existing session for start_with_cache, creating new: %s", e)
                    self._session = None

            self._session = mtk.LiveSyncSession(
                config=config,
                model_db=model_db,
            )
            rc = parse_region_chunks(
                region_chunks if region_chunks is not None else self._config_params.get("region_chunks", "4"),
                default=0,
            )
            self.set_region_chunks(rc)
            if self._skin_cache_dir:
                try:
                    self._session.set_skin_cache_dir(self._skin_cache_dir)
                except Exception as e:
                    logger.debug("Failed setting skin cache dir on new session: %s", e)

            _start_cached_native(self._session)
            self._is_active = True
            self._is_connected = False
            self._connection_status = "CONNECTING..."
            logger.info("LiveSyncSession started with cache connecting to %s", url)
            return True
        except Exception as e:
            self._last_error = str(e)
            logger.error("Failed to start LiveSyncSession with cache: %s", e)
            self._session = None
            self._is_active = False
            self._is_connected = False
            self._connection_status = "DISCONNECTED"
            self._release_cache_lock()
            return False

    def connect_auto(
        self,
        url: str = "ws://127.0.0.1:21924",
        auto_reconnect: bool = True,
        max_reconnect_attempts: int = 5,
        model_db: Optional[Any] = None,
        atlas: Optional[Any] = None,
        enable_ao: Optional[bool] = None,
        mesh_fluids: Optional[bool] = None,
        origin_mode: Optional[str] = None,
        origin_anchor: Optional[Tuple[float, float, float]] = None,
        weld_mode: Optional[str] = None,
        num_threads: Optional[int] = None,
        biome_resolver: Optional[Any] = None,
        custom_aliases: Optional[Any] = None,
        colormaps: Optional[Any] = None,
        auth_token: Optional[str] = None,
        prefs: Optional[Any] = None,
        enable_animated_textures: Optional[bool] = None,
        enable_ctm: Optional[bool] = None,
        smooth_biome_blend: Optional[bool] = None,
        enable_greedy_meshing: Optional[bool] = None,
        unknown_block_strategy: Optional[str] = None,
        region_chunks: Optional[Any] = None,
        cached_uuid: Optional[str] = None,
        cached_epoch: int = 0,
        cached_sequence: int = 0,
        cached_state_hash: Optional[Any] = None,
        cached_dimension: str = "minecraft:overworld",
        cached_bounds: Optional[Any] = None,
        point_cloud: Optional[Any] = None,
    ) -> bool:
        """Unified connect entrypoint: verifies fast-reconnect in Rust and falls back to full baseline."""
        is_ipc = isinstance(url, str) and url.strip().lower().startswith("ipc://")
        if not is_ipc and not is_online_access_allowed():
            self._last_error = ONLINE_ACCESS_DENIED_MESSAGE
            logger.warning("Refused LiveSync connect_auto: %s", ONLINE_ACCESS_DENIED_MESSAGE)
            return False

        config, clean_token, mtk = self._prepare_config(
            url=url,
            model_db=model_db,
            atlas=atlas,
            enable_ao=enable_ao,
            mesh_fluids=mesh_fluids,
            biome_resolver=biome_resolver,
            custom_aliases=custom_aliases,
            num_threads=num_threads,
            auth_token=auth_token,
            enable_animated_textures=enable_animated_textures,
            colormaps=colormaps,
            smooth_biome_blend=smooth_biome_blend,
            prefs=prefs,
            weld_mode=weld_mode,
            origin_mode=origin_mode,
            origin_anchor=origin_anchor,
            enable_ctm=enable_ctm,
            enable_greedy_meshing=enable_greedy_meshing,
            unknown_block_strategy=unknown_block_strategy,
            region_chunks=region_chunks,
        )
        if config is None or mtk is None:
            return False

        bounds_arg = None
        if cached_bounds is not None and len(cached_bounds) == 6:
            bounds_arg = [int(x) for x in cached_bounds]

        try:
            self._last_error = ""
            if self._session is None:
                self._session = mtk.LiveSyncSession(config=config, model_db=model_db)
            else:
                self._session.hot_reload(config, model_db)

            rc = parse_region_chunks(
                region_chunks if region_chunks is not None else self._config_params.get("region_chunks", "4"),
                default=0,
            )
            self.set_region_chunks(rc)
            if self._skin_cache_dir:
                try:
                    self._session.set_skin_cache_dir(self._skin_cache_dir)
                except Exception:
                    pass

            used_fast = self._session.connect_auto(
                url=url,
                auto_reconnect=auto_reconnect,
                max_reconnect_attempts=max_reconnect_attempts,
                auth_token=clean_token,
                cached_uuid=cached_uuid or None,
                cached_epoch=int(cached_epoch or 0),
                cached_sequence=int(cached_sequence or 0),
                cached_state_hash=cached_state_hash,
                cached_dimension=cached_dimension or "minecraft:overworld",
                cached_bounds=bounds_arg,
                point_cloud=point_cloud,
            )
            self._is_active = True
            self._connection_status = "CONNECTING..."
            logger.info(
                "Started LiveSyncSession (%s) connecting to %s",
                "0ms fast-reconnect" if used_fast else "full baseline",
                url,
            )
            return True
        except Exception as e:
            self._last_error = str(e)
            logger.error("Failed to start LiveSyncSession (connect_auto): %s", e)
            self._is_active = False
            self._is_connected = False
            self._connection_status = "DISCONNECTED"
            self._release_cache_lock()
            return False

    def check_and_reload_dirty_cache(
        self,
        prefs=None,
        force: bool = False,
        options: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """
        Checks whether the on-disk asset cache has been modified or recompiled.
        If dirty (or force=True):
        1. Reloads latest BakedAtlas, BakedModelDatabase, and BiomeResolver from disk.
        2. Updates the native LiveSyncSession config and model database.
        3. Clears dirty section mesh cache in Rust.
        """
        sync_mod = _get_sync_mod()
        if sync_mod is not None:
            check_cache_dirty = sync_mod.check_cache_dirty
            load_model_db = sync_mod.load_baked_model_database
            load_atlas = sync_mod.load_baked_atlas_from_cache
            load_biome_resolver = sync_mod.load_biome_resolver_from_cache
            load_colormaps = getattr(sync_mod, "load_colormaps_from_cache", None)
            get_configured_ctm_solver = getattr(sync_mod, "get_configured_ctm_solver", None)
            mtk = sync_mod.get_libmtk()
        else:
            from ..assets import (
                check_cache_dirty,
                load_baked_model_database as load_model_db,
                load_baked_atlas_from_cache as load_atlas,
                load_biome_resolver_from_cache as load_biome_resolver,
                load_colormaps_from_cache as load_colormaps,
                get_configured_ctm_solver,
            )
            from ..engine import get_libmtk
            mtk = get_libmtk()

        if load_colormaps is None:
            from ..assets import load_colormaps_from_cache as load_colormaps

        is_dirty, current_fp, current_ts = check_cache_dirty(
            self._cached_manifest_fingerprint,
            self._cached_manifest_timestamp,
            prefs=prefs,
        )

        if not is_dirty and not force:
            return False

        logger.info(
            "Dirty cache detected (fp: %s -> %s, ts: %s -> %s). Hot-reloading assets...",
            self._cached_manifest_fingerprint,
            current_fp,
            self._cached_manifest_timestamp,
            current_ts,
        )

        new_model_db = load_model_db(prefs)
        new_atlas = load_atlas(prefs)
        new_biome_resolver = load_biome_resolver(prefs)
        new_colormaps = load_colormaps(prefs)

        if self._session is not None and (
            current_fp is None or new_model_db is None or new_atlas is None
        ):
            logger.warning(
                "Aborting hot-reload for active LiveSyncSession: on-disk asset cache is missing or incomplete (fp=%s, model_db=%s, atlas=%s).",
                current_fp,
                new_model_db is not None,
                new_atlas is not None,
            )
            return False

        self._model_db = new_model_db
        self._atlas = new_atlas
        self._biome_resolver = new_biome_resolver
        self._colormaps = new_colormaps
        self._cached_manifest_fingerprint = current_fp
        self._cached_manifest_timestamp = current_ts

        if self._session is not None and mtk is not None:
            explicit_opts = {k: self._config_params.get(k) for k in MESHING_OPTION_KEYS}
            if options:
                explicit_opts.update(options)
            resolved_opts = resolve_meshing_options(
                explicit=explicit_opts,
                prefs=prefs,
                log=logger,
            )
            num_threads = self._config_params.get("num_threads", None)
            unknown_strategy = (
                options.get("unknown_block_strategy")
                if options and options.get("unknown_block_strategy") is not None
                else self._config_params.get("unknown_block_strategy")
            )
            if unknown_strategy is None and prefs is not None:
                unknown_strategy = getattr(prefs, "unknown_block_strategy", "FALLBACK_CUBE")
            self._config_params.update(resolved_opts)
            if unknown_strategy is not None:
                self._config_params["unknown_block_strategy"] = unknown_strategy
            ctm_solver = (
                get_configured_ctm_solver(prefs)
                if (resolved_opts["enable_ctm"] and get_configured_ctm_solver is not None)
                else None
            )
            try:
                effective_anchor = self._config_params.get("_effective_origin_anchor")
                if effective_anchor is None and self._session is not None and hasattr(self._session, "origin_anchor"):
                    effective_anchor = self._session.origin_anchor
                new_config = build_mesher_config(
                    mtk,
                    enable_ao=resolved_opts["enable_ao"],
                    mesh_fluids=resolved_opts["mesh_fluids"],
                    z_up=True,
                    origin_anchor=effective_anchor,
                    weld_mode=resolved_opts["weld_mode"],
                    num_threads=num_threads,
                    atlas=new_atlas,
                    biome_resolver=new_biome_resolver,
                    ctm_solver=ctm_solver,
                    colormaps=new_colormaps,
                    custom_aliases=self._custom_aliases,
                    enable_animated_textures=resolved_opts["enable_animated_textures"],
                    smooth_biome_blend=resolved_opts["smooth_biome_blend"],
                    enable_greedy_meshing=resolved_opts["enable_greedy_meshing"],
                    unknown_block_strategy=unknown_strategy,
                )
            except Exception:
                new_config = None

            try:
                self._session.hot_reload(new_config, new_model_db)
            except Exception as e:
                logger.warning("Session hot_reload failed: %s", e)

        return True
