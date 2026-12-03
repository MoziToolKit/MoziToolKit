"""Regression tests for Live Sync Blender status bar progress reporter lifecycle."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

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


class _FakeReporter:
    def __init__(self):
        self.close_count = 0

    def close(self):
        self.close_count += 1


class _FakeWorkspace:
    def __init__(self):
        self.status_history = []

    def status_text_set(self, text):
        self.status_history.append(text)


class _FakeWindowManager:
    def __init__(self):
        self.begin_calls = []
        self.update_calls = []
        self.end_count = 0
        self.windows = []

    def progress_begin(self, start, end):
        self.begin_calls.append((start, end))

    def progress_update(self, value):
        self.update_calls.append(value)

    def progress_end(self):
        self.end_count += 1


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
        rep = _FakeReporter()

        with patch.object(progress_state, "bpy", fake_bpy):
            progress_state._progress_reporter = rep

            # First WORLD_MESH_READY schedules a 1.5s delayed close
            progress_state.close_progress_reporter(delay_sec=1.5)
            self.assertIsNone(progress_state._progress_reporter)
            self.assertIs(progress_state._pending_close_reporter, rep)
            self.assertEqual(len(timers._callbacks), 1)
            self.assertEqual(rep.close_count, 0)

            # Second WORLD_MESH_READY arrives before 1.5s elapses and calls delayed close again
            progress_state.close_progress_reporter(delay_sec=1.5)
            self.assertIs(progress_state._pending_close_reporter, rep)
            self.assertEqual(len(timers._callbacks), 1)
            self.assertEqual(rep.close_count, 0)

            # When the timer finally fires, rep.close() MUST be invoked
            timers.fire_all()
            self.assertEqual(rep.close_count, 1)
            self.assertIsNone(progress_state._pending_close_reporter)
            self.assertIsNone(progress_state._delayed_close_callback)

    def test_immediate_close_closes_pending_delayed_reporter(self):
        timers = _FakeTimers()
        fake_bpy = SimpleNamespace(app=SimpleNamespace(timers=timers), context=None)
        rep = _FakeReporter()

        with patch.object(progress_state, "bpy", fake_bpy):
            progress_state._progress_reporter = rep
            progress_state.close_progress_reporter(delay_sec=1.5)
            progress_state.close_progress_reporter(delay_sec=0.0)
            self.assertEqual(rep.close_count, 1)
            self.assertEqual(len(timers._callbacks), 0)
            self.assertIsNone(progress_state._pending_close_reporter)

    def test_reporter_close_clears_captured_workspace_even_when_context_workspace_is_none(self):
        workspace = _FakeWorkspace()
        wm = _FakeWindowManager()
        ctx = SimpleNamespace(window_manager=wm, workspace=workspace)
        reporter = BlenderProgressReporter(context=ctx, total=100, title="Live Sync")
        reporter.start()
        reporter.update(50, 100, message="Meshing")

        # Simulate timer callback where context.workspace has become None
        ctx.workspace = None
        reporter.close()

        self.assertGreaterEqual(len(workspace.status_history), 2)
        self.assertIsNone(workspace.status_history[-1])
        self.assertEqual(wm.end_count, 1)


if __name__ == "__main__":
    unittest.main()
