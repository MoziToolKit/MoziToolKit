# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2020-2026 Mozi Arasaka (mozi1924)
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version, subject to the Additional Terms
# pursuant to GNU AGPLv3 Section 7 in ADDITIONAL_TERMS.md.
#
# This program is distributed in the hope that it will be useful, but
# WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
# Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.

# 0. Early development bootstrap: ensure dev/lib (.so) is mounted on sys.path
try:
    from .dev import loader
    loader.setup_dev_environment()
except ImportError:
    pass


from . import bridge
from . import i18n
from . import operators
from . import ui


def register():
    try:
        from .utils.diagnostics import install_diagnostics_log_handler
        install_diagnostics_log_handler()
    except Exception:
        pass

    # 1. Development environment & local native library mounting
    try:
        from . import dev
        dev.register()
    except ImportError:
        pass

    i18n.register()
    operators.register()
    ui.register()

    try:
        from .utils.materials.builder.atlas_refresh import register_undo_handlers
        register_undo_handlers()
        from .utils.point_cloud.dirty_tracker import register_dirty_tracker
        register_dirty_tracker()
    except Exception:
        pass

    # Hydrate AddonPreferences from ConfigManager, push thread budget, and schedule
    # background launcher discovery so import/sync features unlock without opening Preferences.
    try:
        from .utils.assets.instance_scan import bootstrap_addon_preferences_and_scan

        bootstrap_addon_preferences_and_scan()
    except Exception:
        pass


def unregister():
    try:
        from .utils.assets.instance_scan import cancel_startup_bootstrap

        cancel_startup_bootstrap()
    except Exception:
        pass

    try:
        from .utils.materials.builder.atlas_refresh import unregister_undo_handlers
        unregister_undo_handlers()
        from .utils.point_cloud.dirty_tracker import unregister_dirty_tracker
        unregister_dirty_tracker()
    except Exception:
        pass

    try:
        from .utils.world.streamer import cancel_active_region_streams
        cancel_active_region_streams()
    except Exception:
        pass

    try:
        from .bridge.selector import close_all_selector_sessions
        close_all_selector_sessions()
    except Exception:
        pass

    try:
        from .bridge.sync import reset_sync_bridge_session
        reset_sync_bridge_session()
    except Exception:
        pass

    try:
        from .bridge.world import clear_world_sessions
        clear_world_sessions()
    except Exception:
        pass

    try:
        from .bridge.assets import invalidate_asset_cache_memory
        invalidate_asset_cache_memory()
    except Exception:
        pass

    try:
        from .utils.assets.instance_scan import wait_for_background_scan
        wait_for_background_scan(timeout=0.5)
    except Exception:
        pass

    ui.unregister()
    operators.unregister()
    i18n.unregister()

    try:
        from . import dev
        dev.unregister()
    except Exception:
        pass

    try:
        from .utils.diagnostics import uninstall_diagnostics_log_handler
        uninstall_diagnostics_log_handler()
    except Exception:
        pass


