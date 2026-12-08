"""Regression tests for asset cache locking across Live Sync, meshing, precompile, and UI."""

from __future__ import annotations

import os
import tempfile
import types
import unittest
from unittest.mock import patch

import MoziToolKit.operators.preferences.op_packs as op_packs
from MoziToolKit.bridge.assets import acquire_cache_lock, get_cache_lock_status, precompile_stack
from MoziToolKit.bridge.engine import get_libmtk
from MoziToolKit.operators.op_precompile import (
    MOZI_OT_clear_cache,
    MOZI_OT_precompile_cache,
    MOZI_OT_prune_cache,
)
from MoziToolKit.ui.preferences import MOZI_AddonPreferences
from MoziToolKit.utils.assets import (
    begin_cache_task,
    clear_cache,
    end_cache_task,
    get_cache_lock_state,
    get_cache_stats,
    prune_cache,
)


class _DummyOp:
    def __init__(self):
        self.reported = []

    def report(self, level, message):
        self.reported.append((level, message))


class _RecordingLayout:
    def __init__(self, calls=None, enabled=True):
        self.calls = calls if calls is not None else []
        self.children = []
        self.enabled = enabled
        self.alert = False

    def _child(self):
        child = _RecordingLayout(self.calls, enabled=self.enabled)
        self.children.append(child)
        return child

    def row(self, align=False):
        return self._child()

    def column(self, align=False):
        return self._child()

    def box(self):
        return self._child()

    def label(self, text="", icon="NONE"):
        self.calls.append(("label", text, icon, self.enabled))

    def prop(self, data, name, **kwargs):
        self.calls.append(("prop", name, self.enabled))

    def operator(self, idname, **kwargs):
        self.calls.append(("operator", idname, self.enabled))
        return types.SimpleNamespace()

    def separator(self, factor=1.0):
        pass

    def template_list(self, *args, **kwargs):
        self.calls.append(("template_list", args[0], self.enabled))


class TestAssetCacheLocking(unittest.TestCase):
    def _make_prefs(self, cache_dir: str):
        pack = types.SimpleNamespace(
            name="Vanilla",
            path=os.path.join(cache_dir, "vanilla.jar"),
            enabled=True,
            pack_type="VANILLA_CLIENT",
            pack_type_source="AUTO",
            detected_kind="VANILLA_CLIENT",
        )
        return types.SimpleNamespace(
            resource_packs=[pack],
            resource_packs_index=0,
            show_advanced_packs=True,
            detected_instances_launcher_filter="ALL",
            detected_instance_id="NONE",
            cache_dir=cache_dir,
            thread_count=0,
        )

    def test_clear_cache_and_precompile_blocked_during_reader_lock(self):
        mtk = get_libmtk()
        self.assertIsNotNone(mtk)
        with tempfile.TemporaryDirectory() as tmp:
            prefs = self._make_prefs(tmp)
            pkg = os.path.join(tmp, "dummy.mtkcache")
            with open(pkg, "wb") as f:
                f.write(b"stub")

            guard = acquire_cache_lock(prefs, exclusive=False, reason="Live Sync is active")
            try:
                st = get_cache_lock_status(prefs)
                self.assertTrue(st["is_locked"])
                self.assertEqual(st["mode"], "READING")

                with self.assertRaises(RuntimeError):
                    clear_cache(prefs)
                self.assertTrue(os.path.exists(pkg))

                with self.assertRaises(RuntimeError):
                    precompile_stack(prefs, stack=types.SimpleNamespace(get_pack_count=lambda: 1), cache_dir=tmp)

                ctx = types.SimpleNamespace()
                with patch("MoziToolKit.operators.op_precompile.get_prefs", return_value=prefs), patch(
                    "MoziToolKit.operators.op_precompile.can_execute_asset_pipeline",
                    return_value=(True, ""),
                ):
                    self.assertFalse(MOZI_OT_clear_cache.poll(ctx))
                    self.assertFalse(MOZI_OT_precompile_cache.poll(ctx))

                    op_clear = _DummyOp()
                    self.assertEqual(MOZI_OT_clear_cache.execute(op_clear, ctx), {"CANCELLED"})
                    op_pre = _DummyOp()
                    self.assertEqual(MOZI_OT_precompile_cache.execute(op_pre, ctx), {"CANCELLED"})

                import MoziToolKit.ui.preferences_packs as packs_ui

                with patch.object(packs_ui, "_safe_get_prefs", return_value=prefs):
                    for op_cls in (
                        op_packs.MOZI_OT_pack_add,
                        op_packs.MOZI_OT_pack_remove,
                        op_packs.MOZI_OT_pack_move,
                        op_packs.MOZI_OT_pack_detect,
                        op_packs.MOZI_OT_scan_instances,
                        op_packs.MOZI_OT_pick_custom_instance_dir,
                    ):
                        self.assertFalse(op_cls.poll(ctx), f"{op_cls.__name__}.poll must be False when locked")
                        inst = _DummyOp()
                        self.assertEqual(op_cls.execute(inst, ctx), {"CANCELLED"})
            finally:
                guard.release()

            self.assertFalse(get_cache_lock_status(prefs)["is_locked"])
            clear_cache(prefs)
            self.assertFalse(os.path.exists(pkg))

    def test_host_task_registration_and_ui_disables_controls(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefs = self._make_prefs(tmp)
            token, guard = begin_cache_task(prefs, exclusive=False, reason="Mesh build in progress")
            try:
                locked, mode, reason = get_cache_lock_state(prefs)
                self.assertTrue(locked)
                self.assertEqual(mode, "READING")
                self.assertIn("Mesh build", reason)

                layout = _RecordingLayout()
                with patch("MoziToolKit.utils.assets.get_ui_asset_cache_status", return_value="READY"):
                    MOZI_AddonPreferences.draw_resource_packs(prefs, layout, None)

                # Pack stack list, pack mutators, and instance controls must all be disabled
                pack_list_calls = [c for c in layout.calls if c[0] == "template_list"]
                self.assertTrue(pack_list_calls)
                self.assertTrue(all(not c[2] for c in pack_list_calls))

                op_enabled = {c[1]: c[2] for c in layout.calls if c[0] == "operator"}
                self.assertFalse(op_enabled["mozi.pack_add"])
                self.assertFalse(op_enabled["mozi.pack_remove"])
                self.assertFalse(op_enabled["mozi.scan_instances"])
                # Open cache folder remains enabled (read-only browsing allowed)
                self.assertTrue(op_enabled["mozi.open_cache_folder"])
            finally:
                end_cache_task(token, guard)

            locked_after, _m, _r = get_cache_lock_state(prefs)
            self.assertFalse(locked_after)

    def test_prune_cache_respects_budget_and_locks(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefs = self._make_prefs(tmp)
            prefs.max_cache_size_mb = 1
            old_pkg = os.path.join(tmp, "old.mtkcache")
            new_pkg = os.path.join(tmp, "new.mtkcache")
            chunk = b"x" * (700 * 1024)
            with open(old_pkg, "wb") as f:
                f.write(chunk)
            with open(new_pkg, "wb") as f:
                f.write(chunk)

            now = __import__("time").time()
            os.utime(old_pkg, (now - 300, now - 300))
            os.utime(new_pkg, (now - 10, now - 10))

            stats_before = get_cache_stats(prefs, force_refresh=True)
            self.assertTrue(stats_before["over_limit"])
            self.assertEqual(stats_before["limit_mb"], 1)

            guard = acquire_cache_lock(prefs, exclusive=False, reason="Live Sync active")
            try:
                ctx = types.SimpleNamespace()
                with patch("MoziToolKit.operators.op_precompile.get_prefs", return_value=prefs):
                    self.assertFalse(MOZI_OT_prune_cache.poll(ctx))
                    op_prune = _DummyOp()
                    self.assertEqual(MOZI_OT_prune_cache.execute(op_prune, ctx), {"CANCELLED"})
                with self.assertRaises(RuntimeError):
                    prune_cache(prefs)
            finally:
                guard.release()

            ctx = types.SimpleNamespace()
            with patch("MoziToolKit.operators.op_precompile.get_prefs", return_value=prefs):
                self.assertTrue(MOZI_OT_prune_cache.poll(ctx))
                op_prune = _DummyOp()
                self.assertEqual(MOZI_OT_prune_cache.execute(op_prune, ctx), {"FINISHED"})

            self.assertFalse(os.path.exists(old_pkg))
            self.assertTrue(os.path.exists(new_pkg))
            stats_after = get_cache_stats(prefs, force_refresh=True)
            self.assertFalse(stats_after["over_limit"])


if __name__ == "__main__":
    unittest.main()
