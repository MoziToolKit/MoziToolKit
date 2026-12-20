"""
Unit tests for the Unified Engine Bridge (bridge/engine.py).
Validates dynamic loading, graceful fallbacks, and bridge encapsulation across all modules.
"""

import pytest


class TestEngineBridge:
    def test_engine_resolution_and_info(self):
        from MoziToolKit.bridge import engine
        from MoziToolKit.bridge.engine import get_libmtk, has_libmtk, require_libmtk, get_engine_info

        assert has_libmtk() is True
        mtk = get_libmtk()
        assert mtk is not None
        assert require_libmtk() is mtk

        info = get_engine_info()
        assert info["available"] is True
        assert "mode" in info
        assert "path" in info
        assert "version" in info
        assert info["version"] != "Unknown"
        assert len(info["version"]) > 0
        assert info["api_version"] == engine.REQUIRED_API_VERSION
        assert info["dna_available"] is True
        assert info["dna_version"] != "Unknown"
        assert len(info["dna_version"]) > 0
        assert info["dna_api_version"] == engine.REQUIRED_DNA_API_VERSION
        assert info["selector_version"] != "Unknown"
        assert info["selector_api_version"] == engine.REQUIRED_SELECTOR_API_VERSION

    def test_dynamic_attributes_on_bridges(self):
        """Verifies PEP 562 dynamic attributes resolve correctly without static freeze."""
        from MoziToolKit.bridge import assets, extrude, material, mesh, subdivide, texture, uv

        # Dynamic classes in material bridge
        assert hasattr(material, "BiomeResolver")
        assert material.BiomeResolver is not None
        assert hasattr(material, "BakedAtlas")
        assert material.is_material_bridge_available() is True

        # Dynamic classes in mesh bridge
        assert hasattr(mesh, "MeshData")

        # The undocumented `mtk_py` / `libmtk_py` / `HAS_LIBMTK` module aliases are retired: every
        # consumer resolves the native module through `bridge.engine`.
        for module in (material, mesh, uv, subdivide, texture, extrude, assets):
            for alias in ("mtk_py", "libmtk_py", "HAS_LIBMTK"):
                assert not hasattr(module, alias), (
                    f"retired alias {module.__name__}.{alias} leaked back"
                )

    def test_rejects_missing_or_mismatched_native_api(self, monkeypatch):
        from MoziToolKit.bridge import engine

        class Missing:
            pass

        class Mismatched:
            @staticmethod
            def api_version():
                return 99

        monkeypatch.setattr(engine, "_libmtk", None)
        monkeypatch.setattr(engine, "_api_error", None)
        assert engine._validate_native_api(Missing()) is False
        assert "api_version" in (engine.get_api_error() or "")

        assert engine._validate_native_api(Mismatched()) is False
        assert "incompatible" in (engine.get_api_error() or "")

        class Matching:
            @staticmethod
            def api_version():
                return engine.REQUIRED_API_VERSION

        assert engine._validate_native_api(Matching()) is True
        assert engine.get_api_error() is None

    def test_standalone_dna_adapter_is_separate(self):
        from MoziToolKit.bridge.engine import (
            REQUIRED_DNA_API_VERSION,
            get_libmtk,
            get_libmtk_dna,
            has_libmtk_dna,
        )

        assert has_libmtk_dna() is True
        dna = get_libmtk_dna()
        assert dna is not None
        assert dna.api_version() == REQUIRED_DNA_API_VERSION
        core = get_libmtk()
        assert core is not None
        assert not hasattr(getattr(core, "unstable", None), "blender_dna")

    def test_rejects_mismatched_dna_api(self):
        from MoziToolKit.bridge import engine

        class Missing:
            pass

        class Mismatched:
            @staticmethod
            def api_version():
                return 99

        assert engine._validate_dna_api(Missing()) is False
        assert "api_version" in (engine.get_dna_api_error() or "")

        assert engine._validate_dna_api(Mismatched()) is False
        assert "incompatible" in (engine.get_dna_api_error() or "")

        class Matching:
            @staticmethod
            def api_version():
                return engine.REQUIRED_DNA_API_VERSION

        assert engine._validate_dna_api(Matching()) is True
        assert engine.get_dna_api_error() is None

    def test_rejects_mismatched_selector_api(self):
        from MoziToolKit.bridge import engine

        class Missing:
            pass

        class Mismatched:
            @staticmethod
            def api_version():
                return 99

        assert engine._validate_selector_api(Missing()) is False
        assert "api_version" in (engine.get_selector_api_error() or "")

        assert engine._validate_selector_api(Mismatched()) is False
        assert "incompatible" in (engine.get_selector_api_error() or "")

        class Matching:
            @staticmethod
            def api_version():
                return engine.REQUIRED_SELECTOR_API_VERSION

        assert engine._validate_selector_api(Matching()) is True
        assert engine.get_selector_api_error() is None

    def test_packaged_dev_channel_version_gate(self, tmp_path, monkeypatch):
        import json
        from MoziToolKit.bridge import engine

        (tmp_path / "blender_manifest.toml").write_text(
            'id = "mozitoolkit"\nversion = "2.0.0-dev.1796630500"\n',
            encoding="utf-8",
        )
        (tmp_path / "build_info.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "channel": "dev",
                    "addon_version": "2.0.0-dev.1796630500",
                    "libmtk_py_version": "2.0.0.dev1796630000",
                    "libmtk_blender_dna_version": "2.0.0.dev1796630000",
                    "libmtk_selector_version": "2.0.0.dev1796630000",
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(engine, "_ADDON_ROOT", tmp_path)

        class DevMatch:
            @staticmethod
            def api_version():
                return engine.REQUIRED_API_VERSION

            @staticmethod
            def version():
                return "2.0.0.dev1796630000"

        class DevDnaMatch:
            @staticmethod
            def api_version():
                return engine.REQUIRED_DNA_API_VERSION

            @staticmethod
            def version():
                return "2.0.0.dev1796630000"

        class StaleNative:
            @staticmethod
            def api_version():
                return engine.REQUIRED_API_VERSION

            @staticmethod
            def version():
                return "2.0.0.dev1796600000"

        class DevSelectorMatch:
            @staticmethod
            def api_version():
                return engine.REQUIRED_SELECTOR_API_VERSION

            @staticmethod
            def version():
                return "2.0.0.dev1796630000"

        assert engine._validate_native_api(DevMatch()) is True
        assert engine.get_api_error() is None
        assert engine._validate_dna_api(DevDnaMatch()) is True
        assert engine.get_dna_api_error() is None
        assert engine._validate_selector_api(DevSelectorMatch()) is True
        assert engine.get_selector_api_error() is None

        # Mismatched native version is rejected even when api_version matches.
        assert engine._validate_native_api(StaleNative()) is False
        assert "2.0.0.dev1796630000" in (engine.get_api_error() or "")

        # When disk wheel metadata already matches expected, error prompts user to restart Blender.
        monkeypatch.setattr(
            engine,
            "_read_installed_wheel_version",
            lambda dist: "2.0.0.dev1796630000" if dist == "libmtk_py" else None,
        )
        assert engine._validate_native_api(StaleNative()) is False
        assert "restart Blender" in (engine.get_api_error() or "")

    def test_packaged_release_channel_requires_exact_alignment(self, tmp_path, monkeypatch):
        import json
        from MoziToolKit.bridge import engine

        (tmp_path / "blender_manifest.toml").write_text(
            'id = "mozitoolkit"\nversion = "2.0.0"\n',
            encoding="utf-8",
        )
        (tmp_path / "build_info.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "channel": "release",
                    "addon_version": "2.0.0",
                    "libmtk_py_version": "2.0.0",
                    "libmtk_blender_dna_version": "2.0.0",
                    "libmtk_selector_version": "2.0.0",
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(engine, "_ADDON_ROOT", tmp_path)

        class ReleaseMatch:
            @staticmethod
            def api_version():
                return engine.REQUIRED_API_VERSION

            @staticmethod
            def version():
                return "2.0.0"

        class DevLeak:
            @staticmethod
            def api_version():
                return engine.REQUIRED_API_VERSION

            @staticmethod
            def version():
                return "2.0.0.dev1796630000"

        class DnaMismatch:
            @staticmethod
            def api_version():
                return engine.REQUIRED_DNA_API_VERSION

            @staticmethod
            def version():
                return "2.0.1"

        assert engine._validate_native_api(ReleaseMatch()) is True
        assert engine.get_api_error() is None

        assert engine._validate_native_api(DevLeak()) is False
        assert "cannot load dev" in (engine.get_api_error() or "")

        assert engine._validate_dna_api(DnaMismatch()) is False
        assert "expected 2.0.0" in (engine.get_dna_api_error() or "")

    def test_packaged_addon_missing_build_info_is_rejected(self, tmp_path, monkeypatch):
        from MoziToolKit.bridge import engine

        # tmp_path has neither dev/ nor build_info.json -> treated as tampered packaged install.
        monkeypatch.setattr(engine, "_ADDON_ROOT", tmp_path)

        class Matching:
            @staticmethod
            def api_version():
                return engine.REQUIRED_API_VERSION

            @staticmethod
            def version():
                return "2.0.0"

        assert engine._validate_native_api(Matching()) is False
        assert "build_info.json" in (engine.get_api_error() or "")

    def test_system_dependencies_has_libmtk(self):
        """Verifies utils.system.dependencies routes through bridge.engine."""
        from MoziToolKit.utils.system.dependencies import has_libmtk

        assert has_libmtk() is True


class TestThreadPolicy:
    """The native thread budget is pushed once and applies to every parallel entry point."""

    def test_auto_policy_keeps_two_cores_for_the_host(self):
        from MoziToolKit.bridge.engine import apply_thread_count
        from MoziToolKit.bridge.engine import get_libmtk

        mtk = get_libmtk()
        assert mtk is not None and hasattr(mtk, "threading_info"), "native threading_info missing"

        class AutoPrefs:
            thread_count = 0

        workers = apply_thread_count(AutoPrefs())
        info = mtk.threading_info()
        assert info["override"] == 0
        assert workers == info["workers"] == max(1, info["available"] - 2)

    def test_explicit_preference_wins_and_resets(self):
        from MoziToolKit.bridge.engine import apply_thread_count
        from MoziToolKit.bridge.engine import get_libmtk

        mtk = get_libmtk()
        assert mtk is not None and hasattr(mtk, "threading_info")

        class FixedPrefs:
            thread_count = 3

        assert apply_thread_count(FixedPrefs()) == 3
        assert mtk.threading_info()["workers"] == 3

        class AutoPrefs:
            thread_count = 0

        workers = apply_thread_count(AutoPrefs())
        assert mtk.threading_info()["override"] == 0
        assert workers == max(1, mtk.threading_info()["available"] - 2)


class TestEngineLifecycleStateMachine:
    """Verifies the READY / RESTART_REQUIRED / ERROR lifecycle state machine and safe registration."""

    def _make_packaged_root(self, tmp_path, *, addon_ver="2.0.0-beta.2", wheel_ver="2.0.0b2", wheel_name=None):
        import json

        (tmp_path / "blender_manifest.toml").write_text(
            f'id = "mozitoolkit"\nversion = "{addon_ver}"\n',
            encoding="utf-8",
        )
        build_info = {
            "schema_version": 1,
            "channel": "beta",
            "addon_version": addon_ver,
            "libmtk_py_version": wheel_ver,
            "libmtk_blender_dna_version": wheel_ver,
            "libmtk_selector_version": wheel_ver,
        }
        (tmp_path / "build_info.json").write_text(json.dumps(build_info), encoding="utf-8")
        if wheel_name:
            wheels_dir = tmp_path / "wheels"
            wheels_dir.mkdir(exist_ok=True)
            (wheels_dir / wheel_name).write_bytes(b"")
        return build_info

    def test_first_install_windows_restart_then_ready(self, tmp_path):
        from MoziToolKit.bridge.engine_lifecycle import (
            ENGINE_STATE_READY,
            ENGINE_STATE_RESTART_REQUIRED,
            LIFECYCLE_STATE_FILENAME,
            evaluate_engine_lifecycle,
        )

        addon_root = tmp_path / "addon"
        addon_root.mkdir()
        state_dir = tmp_path / "user_state"
        build_info = self._make_packaged_root(
            addon_root,
            wheel_name="libmtk_py-2.0.0b2-cp311-abi3-win_amd64.whl",
        )

        # First Blender session: DLL cannot be hot-loaded yet -> RESTART_REQUIRED
        res1 = evaluate_engine_lifecycle(
            is_loaded=False,
            addon_root=addon_root,
            build_info=build_info,
            build_info_err=None,
            api_error=None,
            import_error="ImportError: DLL load failed while importing libmtk_py",
            stale_in_memory=False,
            session_id="session-install-1",
            state_dir=state_dir,
            sys_platform="win32",
            machine="AMD64",
        )
        assert res1["state"] == ENGINE_STATE_RESTART_REQUIRED
        assert res1["requires_restart"] is True
        assert res1["artifact_installed"] is True
        assert (state_dir / LIFECYCLE_STATE_FILENAME).is_file()

        # Repeated checks in the same session stay RESTART_REQUIRED
        res1_again = evaluate_engine_lifecycle(
            is_loaded=False,
            addon_root=addon_root,
            build_info=build_info,
            build_info_err=None,
            api_error=None,
            import_error="ImportError: DLL load failed while importing libmtk_py",
            stale_in_memory=False,
            session_id="session-install-1",
            state_dir=state_dir,
            sys_platform="win32",
            machine="AMD64",
        )
        assert res1_again["state"] == ENGINE_STATE_RESTART_REQUIRED

        # After restarting Blender (new session), libmtk_py loads -> READY and marker cleared
        res2 = evaluate_engine_lifecycle(
            is_loaded=True,
            addon_root=addon_root,
            build_info=build_info,
            build_info_err=None,
            api_error=None,
            import_error=None,
            stale_in_memory=False,
            session_id="session-restart-2",
            state_dir=state_dir,
            sys_platform="win32",
            machine="AMD64",
        )
        assert res2["state"] == ENGINE_STATE_READY
        assert res2["requires_restart"] is False
        assert not (state_dir / LIFECYCLE_STATE_FILENAME).exists()

    def test_persistent_failure_after_restart_escalates_to_error(self, tmp_path):
        from MoziToolKit.bridge.engine_lifecycle import (
            ENGINE_STATE_ERROR,
            ENGINE_STATE_RESTART_REQUIRED,
            evaluate_engine_lifecycle,
        )

        addon_root = tmp_path / "addon"
        addon_root.mkdir()
        state_dir = tmp_path / "user_state"
        build_info = self._make_packaged_root(
            addon_root,
            wheel_name="libmtk_py-2.0.0b2-cp311-abi3-win_amd64.whl",
        )

        # Session 1 -> RESTART_REQUIRED
        res1 = evaluate_engine_lifecycle(
            is_loaded=False,
            addon_root=addon_root,
            build_info=build_info,
            build_info_err=None,
            api_error=None,
            import_error="OSError: [WinError 126] The specified module could not be found",
            stale_in_memory=False,
            session_id="session-1",
            state_dir=state_dir,
            sys_platform="win32",
            machine="AMD64",
        )
        assert res1["state"] == ENGINE_STATE_RESTART_REQUIRED

        # Session 2 (post-restart) still fails -> escalates to ERROR (no infinite restart loop)
        res2 = evaluate_engine_lifecycle(
            is_loaded=False,
            addon_root=addon_root,
            build_info=build_info,
            build_info_err=None,
            api_error=None,
            import_error="OSError: [WinError 126] The specified module could not be found",
            stale_in_memory=False,
            session_id="session-2",
            state_dir=state_dir,
            sys_platform="win32",
            machine="AMD64",
        )
        assert res2["state"] == ENGINE_STATE_ERROR
        assert res2["requires_restart"] is False
        assert "WinError 126" in res2["reason"]

        # Upgrading to a newer build resets the pending cycle cleanly
        build_info_next = self._make_packaged_root(
            addon_root,
            addon_ver="2.0.0-beta.3",
            wheel_ver="2.0.0b3",
            wheel_name="libmtk_py-2.0.0b3-cp311-abi3-win_amd64.whl",
        )
        res3 = evaluate_engine_lifecycle(
            is_loaded=False,
            addon_root=addon_root,
            build_info=build_info_next,
            build_info_err=None,
            api_error=None,
            import_error="ImportError: DLL load failed",
            stale_in_memory=False,
            session_id="session-2",
            state_dir=state_dir,
            sys_platform="win32",
            machine="AMD64",
        )
        assert res3["state"] == ENGINE_STATE_RESTART_REQUIRED

    def test_missing_platform_wheel_is_immediate_error(self, tmp_path):
        from MoziToolKit.bridge.engine_lifecycle import (
            ENGINE_STATE_ERROR,
            evaluate_engine_lifecycle,
        )

        addon_root = tmp_path / "addon"
        addon_root.mkdir()
        state_dir = tmp_path / "user_state"
        build_info = self._make_packaged_root(
            addon_root,
            wheel_name="libmtk_py-2.0.0b2-cp311-abi3-macosx_11_0_arm64.whl",
        )

        res = evaluate_engine_lifecycle(
            is_loaded=False,
            addon_root=addon_root,
            build_info=build_info,
            build_info_err=None,
            api_error=None,
            import_error="ModuleNotFoundError: No module named 'libmtk_py'",
            stale_in_memory=False,
            session_id="session-1",
            state_dir=state_dir,
            sys_platform="win32",
            machine="AMD64",
        )
        assert res["state"] == ENGINE_STATE_ERROR
        assert res["artifact_installed"] is False

    def test_stale_in_memory_abi_upgrade_reports_restart_required(self, tmp_path, monkeypatch):
        from MoziToolKit.bridge import engine, engine_lifecycle

        addon_root = tmp_path / "addon"
        addon_root.mkdir()
        state_dir = tmp_path / "user_state"
        self._make_packaged_root(addon_root)

        monkeypatch.setattr(engine, "_ADDON_ROOT", addon_root)
        monkeypatch.setattr(engine_lifecycle, "_STATE_DIR_OVERRIDE", state_dir)
        monkeypatch.setattr(engine, "_libmtk", None)
        monkeypatch.setattr(engine, "_api_error", None)
        monkeypatch.setattr(engine, "_import_error", None)
        monkeypatch.setattr(engine, "_stale_in_memory", False)
        monkeypatch.setattr(engine, "_cached_status_key", None)
        monkeypatch.setattr(engine, "_cached_status_value", None)
        monkeypatch.setattr(
            engine,
            "_read_installed_wheel_version",
            lambda dist: "2.0.0b2" if dist == "libmtk_py" else None,
        )

        class OldAbiModule:
            @staticmethod
            def api_version():
                return engine.REQUIRED_API_VERSION - 1

            @staticmethod
            def version():
                return "2.0.0b1"

        assert engine._validate_native_api(OldAbiModule()) is False
        assert "restart Blender" in (engine.get_api_error() or "")
        assert engine._stale_in_memory is True

        # Ensure get_engine_status() and require_libmtk() report RESTART_REQUIRED
        monkeypatch.setattr(engine, "get_libmtk", lambda: None)
        status = engine.get_engine_status()
        assert status["state"] == engine.ENGINE_STATE_RESTART_REQUIRED
        assert engine.is_restart_required() is True

        with pytest.raises(RuntimeError, match="restart"):
            engine.require_libmtk("world_meshing")

    def test_biome_registration_and_guards_succeed_without_native(self, monkeypatch):
        """When native libmtk_py is not loaded yet, addon registration must NOT raise."""
        import bpy
        from MoziToolKit.bridge import engine
        from MoziToolKit.ui import panel_biome
        from MoziToolKit.utils.assets import guard_eval
        from MoziToolKit.utils.materials.biome import biome as biome_mod
        from MoziToolKit.utils.diagnostics import collect_diagnostics_report

        # 1. BIOME_ENUM_ITEMS keeps the "PLAINS" default so EnumProperty registration succeeds
        monkeypatch.setattr(biome_mod, "has_libmtk", lambda: False)
        fallback_items = biome_mod._get_biome_enum_items()
        ids = [item[0] for item in fallback_items]
        assert "WORLD" in ids
        assert "CUSTOM" in ids
        assert "PLAINS" in ids

        # 2. panel_biome.register() must succeed cleanly without invoking require_libmtk()
        monkeypatch.setattr(panel_biome, "has_libmtk", lambda: False)
        monkeypatch.setattr(panel_biome, "_PLAINS_META", None)
        panel_biome.unregister()
        try:
            panel_biome.register()
            assert hasattr(bpy.types.Object, "mtk_biome")
            assert hasattr(bpy.types.Object, "mtk_biome_temp")
        finally:
            # Restore normal registration state with native loaded
            monkeypatch.setattr(panel_biome, "has_libmtk", lambda: True)
            panel_biome.unregister()
            panel_biome.register()

        # 3. Asset pipeline guard surfaces clear restart message in RESTART_REQUIRED state
        monkeypatch.setattr(guard_eval, "has_libmtk", lambda: False)
        monkeypatch.setattr(
            guard_eval,
            "get_engine_status",
            lambda: {
                "state": engine.ENGINE_STATE_RESTART_REQUIRED,
                "requires_restart": True,
                "reason": "Restart Blender",
            },
        )
        can_run, reason = guard_eval.can_execute_asset_pipeline(None)
        assert can_run is False
        assert "restart" in reason.lower() or "重启" in reason

        # 4. Diagnostics report includes lifecycle state
        report = collect_diagnostics_report()
        assert "Engine State:" in report
        assert "Import Error:" in report

    def test_version_isolated_wheel_packaging_and_hot_resolution(self, tmp_path, monkeypatch):
        """Version-isolated wheels avoid Windows DLL locks and load ahead of stale sys.modules."""
        import base64
        import csv
        import hashlib
        import io
        import sys
        import types
        import zipfile
        from pathlib import Path

        from MoziToolKit import build as mtk_build
        from MoziToolKit.bridge import engine, engine_lifecycle

        # 1. Naming parity between build.py and bridge.engine_lifecycle
        for dist, ver, expected in (
            ("libmtk_py", "2.0.0.dev1797699999", "_libmtk_py_2_0_0_dev1797699999"),
            ("libmtk_blender_dna", "2.0.0b3", "_libmtk_blender_dna_2_0_0b3"),
            ("libmtk_selector", "2.0.0", "_libmtk_selector_2_0_0"),
        ):
            assert engine_lifecycle.isolated_package_name(dist, ver) == expected
            assert mtk_build.isolated_package_name(dist, ver) == expected

        # 2. build.isolate_native_wheel rewrites top-level package + RECORD idempotently
        whl_path = tmp_path / "libmtk_py-2.0.0b3-cp311-abi3-win_amd64.whl"
        init_bytes = b"from .libmtk_py import *\n"
        pyd_bytes = b"fake-pyd-payload"
        meta_bytes = b"Metadata-Version: 2.1\nName: libmtk_py\nVersion: 2.0.0b3\n"
        wheel_bytes = b"Wheel-Version: 1.0\nRoot-Is-Purelib: false\n"
        with zipfile.ZipFile(whl_path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("libmtk_py/__init__.py", init_bytes)
            zf.writestr("libmtk_py/libmtk_py.pyd", pyd_bytes)
            zf.writestr("libmtk_py-2.0.0b3.dist-info/METADATA", meta_bytes)
            zf.writestr("libmtk_py-2.0.0b3.dist-info/WHEEL", wheel_bytes)
            zf.writestr(
                "libmtk_py-2.0.0b3.dist-info/RECORD",
                "libmtk_py/__init__.py,,\nlibmtk_py/libmtk_py.pyd,,\nlibmtk_py-2.0.0b3.dist-info/RECORD,,\n",
            )

        assert mtk_build.isolate_native_wheel(whl_path, "libmtk_py") is True
        # Idempotent on second call
        assert mtk_build.isolate_native_wheel(whl_path, "libmtk_py") is False

        with zipfile.ZipFile(whl_path, "r") as zf:
            names = zf.namelist()
            assert not any(n.startswith("libmtk_py/") for n in names)
            assert "_libmtk_py_2_0_0b3/__init__.py" in names
            assert "_libmtk_py_2_0_0b3/libmtk_py.pyd" in names
            record_rows = list(csv.reader(io.StringIO(zf.read("libmtk_py-2.0.0b3.dist-info/RECORD").decode("utf-8"))))
            record_map = {row[0]: (row[1], row[2]) for row in record_rows if row}
            expected_digest = (
                "sha256="
                + base64.urlsafe_b64encode(hashlib.sha256(pyd_bytes).digest()).rstrip(b"=").decode("ascii")
            )
            assert record_map["_libmtk_py_2_0_0b3/libmtk_py.pyd"] == (expected_digest, str(len(pyd_bytes)))
            assert record_map["libmtk_py-2.0.0b3.dist-info/RECORD"] == ("", "")

        # 3. Packaged bridge.engine prefers version-isolated module ahead of stale sys.modules["libmtk_py"]
        addon_root = tmp_path / "addon"
        addon_root.mkdir()
        self._make_packaged_root(
            addon_root,
            addon_ver="2.0.0-beta.3",
            wheel_ver="2.0.0b3",
            wheel_name="libmtk_py-2.0.0b3-cp311-abi3-win_amd64.whl",
        )

        stale_v2 = types.ModuleType("libmtk_py")
        stale_v2.api_version = lambda: engine.REQUIRED_API_VERSION
        stale_v2.version = lambda: "2.0.0b2"

        fresh_v3 = types.ModuleType("_libmtk_py_2_0_0b3")
        fresh_v3.api_version = lambda: engine.REQUIRED_API_VERSION
        fresh_v3.version = lambda: "2.0.0b3"

        fresh_dna = types.ModuleType("_libmtk_blender_dna_2_0_0b3")
        fresh_dna.api_version = lambda: engine.REQUIRED_DNA_API_VERSION
        fresh_dna.version = lambda: "2.0.0b3"

        fresh_sel = types.ModuleType("_libmtk_selector_2_0_0b3")
        fresh_sel.api_version = lambda: engine.REQUIRED_SELECTOR_API_VERSION
        fresh_sel.version = lambda: "2.0.0b3"
        fresh_sel.is_available = lambda: True

        monkeypatch.setattr(engine, "_ADDON_ROOT", addon_root)
        monkeypatch.setattr(engine, "_libmtk", None)
        monkeypatch.setattr(engine, "_libmtk_dna", None)
        monkeypatch.setattr(engine, "_libmtk_selector", None)
        monkeypatch.setattr(engine, "_api_error", None)
        monkeypatch.setattr(engine, "_import_error", None)
        monkeypatch.setattr(engine, "_stale_in_memory", False)
        monkeypatch.setitem(sys.modules, "libmtk_py", stale_v2)
        monkeypatch.setitem(sys.modules, "_libmtk_py_2_0_0b3", fresh_v3)
        monkeypatch.setitem(sys.modules, "_libmtk_blender_dna_2_0_0b3", fresh_dna)
        monkeypatch.setitem(sys.modules, "_libmtk_selector_2_0_0b3", fresh_sel)

        assert engine.get_libmtk() is fresh_v3
        assert engine.get_libmtk_dna() is fresh_dna
        assert engine.get_libmtk_selector() is fresh_sel
        assert engine.get_engine_status()["state"] == engine.ENGINE_STATE_READY

    def test_bridge_and_biome_do_not_eagerly_bind_native_classes(self):
        """bridge/__init__.py and utils/materials/biome must resolve BakedAtlas/BiomeResolver lazily."""
        import MoziToolKit.bridge as bridge_pkg
        import MoziToolKit.utils.materials.biome as biome_pkg
        import MoziToolKit.utils.materials.biome.biome as biome_mod

        assert "BakedAtlas" not in bridge_pkg.__dict__
        assert "BiomeResolver" not in bridge_pkg.__dict__
        assert "BiomeResolver" not in biome_pkg.__dict__
        assert "BiomeResolver" not in biome_mod.__dict__
        assert bridge_pkg.BakedAtlas is not None
        assert bridge_pkg.BiomeResolver is not None
        assert biome_pkg.BiomeResolver is bridge_pkg.BiomeResolver
        assert biome_mod.BiomeResolver is bridge_pkg.BiomeResolver
