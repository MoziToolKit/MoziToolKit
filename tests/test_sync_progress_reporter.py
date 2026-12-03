"""Regression tests for Live Sync Blender status bar progress reporter lifecycle."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from MoziToolKit.operators.sync import progress_state
from MoziToolKit.utils.progress import BlenderProgressReporter


class _FakeTimers:
    def __init__(self):
        self._callbacks = []

    def register(self, fn, first_interval=0.0):
        self._callbacks.append(fn)

    def unregister(self, fn):
        if fn in self._callbacks:
            self._callbacks.remove(fn)

    def is_registered(self, fn):
        return fn in self._callbacks

    def fire_all(self):
        pending = list(self._callbacks)
        self._callbacks.clear()
        for fn in pending:
            fn()


class TestSyncProgressReporterLifecycle(unittest.TestCase):
    def setUp(self):
        progress_state._progress_reporter = None
        progress_state._pending_close_reporter = None
        progress_state._delayed_close_callback = None

    def tearDown(self):
        progress_state._progress_reporter = None
        progress_state._pending_close_reporter = None
        progress_state._delayed_close_callback = None

    def test_consecutive_delayed_closes_never_leak_status_text(self):
        """
        Regression test: Baseline WORLD_MESH_READY followed within 1.5s by a
        static-entity / map-data WORLD_MESH_READY must NOT drop rep.close().
        """
        timers = _FakeTimers()
        fake_bpy = SimpleNamespace(app=SimpleNamespace(timers=timers), context=None)
        rep = MagicMock()

        with patch.object(progress_state, "bpy", fake_bpy):
            progress_state._progress_reporter = rep

            # First WORLD_MESH_READY schedules a 1.5s delayed close
            progress_state.close_progress_reporter(delay_sec=1.5)
            self.assertIsNone(progress_state._progress_reporter)
            self.assertIs(progress_state._pending_close_reporter, rep)
            self.assertEqual(len(timers._callbacks), 1)
            rep.close.assert_not_called()

            # Second WORLD_MESH_READY arrives before 1.5s elapses and calls delayed close again
            progress_state.close_progress_reporter(delay_sec=1.5)
            self.assertIs(progress_state._pending_close_reporter, rep)
            self.assertEqual(len(timers._callbacks), 1)
            rep.close.assert_not_called()

            # When the timer finally fires, rep.close() MUST be invoked
            timers.fire_all()
            rep.close.assert_called_once()
            self.assertIsNone(progress_state._pending_close_reporter)
            self.assertIsNone(progress_state._delayed_close_callback)

    def test_immediate_close_closes_pending_delayed_reporter(self):
        timers = _FakeTimers()
        fake_bpy = SimpleNamespace(app=SimpleNamespace(timers=timers), context=None)
        rep = MagicMock()

        with patch.object(progress_state, "bpy", fake_bpy):
            progress_state._progress_reporter = rep
            progress_state.close_progress_reporter(delay_sec=1.5)
            progress_state.close_progress_reporter(delay_sec=0.0)
            rep.close.assert_called_once()
            self.assertEqual(len(timers._callbacks), 0)
            self.assertIsNone(progress_state._pending_close_reporter)

    def test_reporter_close_clears_captured_workspace_even_when_context_workspace_is_none(self):
        workspace = MagicMock()
        wm = MagicMock()
        ctx = SimpleNamespace(window_manager=wm, workspace=workspace)
        reporter = BlenderProgressReporter(context=ctx, total=100, title="Live Sync")
        reporter.start()
        reporter.update(50, 100, message="Meshing")

        # Simulate timer callback where context.workspace has become None
        ctx.workspace = None
        reporter.close()

        workspace.status_text_set.assert_called_with(None)
        wm.progress_end.assert_called_once()


if __name__ == "__main__":
    unittest.main()
