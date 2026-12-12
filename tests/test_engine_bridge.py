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
