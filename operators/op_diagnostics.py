"""
Operators for local diagnostics collection and troubleshooting support.
"""

from __future__ import annotations

import bpy

from ..utils.diagnostics import collect_diagnostics_report, record_copied_diagnostics_report


class MOZI_OT_copy_diagnostics(bpy.types.Operator):
    """Collect local MoziToolKit environment info, cache stats, and recent logs to clipboard"""

    bl_idname = "mozi.copy_diagnostics"
    bl_label = "Copy Diagnostic Info"
    bl_options = {"REGISTER"}

    def execute(self, context):
        report = collect_diagnostics_report(context)
        wm = getattr(context, "window_manager", None) or getattr(bpy.context, "window_manager", None)
        if wm is None:
            self.report({"ERROR"}, "Clipboard window manager is unavailable.")
            return {"CANCELLED"}
        wm.clipboard = report
        record_copied_diagnostics_report(report)
        self.report({"INFO"}, "Diagnostic info copied to clipboard (zero telemetry).")
        return {"FINISHED"}


OPERATOR_CLASSES = (MOZI_OT_copy_diagnostics,)
