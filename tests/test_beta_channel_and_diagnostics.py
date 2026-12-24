"""Tests for Public Beta channel alignment, local diagnostics collector/operator, and R2 CDN publisher."""

from __future__ import annotations

import json
import logging
from pathlib import Path
import sys
import unittest
import zipfile

import bpy


class TestBetaChannelVersioning:
    def test_packaged_beta_channel_version_gate(self, tmp_path, monkeypatch):
        from MoziToolKit.bridge import engine

        (tmp_path / "blender_manifest.toml").write_text(
            'id = "mozitoolkit"\nversion = "2.0.0-beta.2"\n',
            encoding="utf-8",
        )
        (tmp_path / "build_info.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "channel": "beta",
                    "addon_version": "2.0.0-beta.2",
                    "libmtk_py_version": "2.0.0b2",
                    "libmtk_blender_dna_version": "2.0.0b2",
                    "libmtk_selector_version": "2.0.0b2",
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(engine, "_ADDON_ROOT", tmp_path)

        class BetaMatch:
            @staticmethod
            def api_version():
                return engine.REQUIRED_API_VERSION

            @staticmethod
            def version():
                return "2.0.0b2"

        class DnaBetaMatch:
            @staticmethod
            def api_version():
                return engine.REQUIRED_DNA_API_VERSION

            @staticmethod
            def version():
                return "2.0.0b2"

        class WrongBeta:
            @staticmethod
            def api_version():
                return engine.REQUIRED_API_VERSION

            @staticmethod
            def version():
                return "2.0.0b1"

        class DevLeak:
            @staticmethod
            def api_version():
                return engine.REQUIRED_API_VERSION

            @staticmethod
            def version():
                return "2.0.0.dev1796630000"

        class SelectorBetaMatch:
            @staticmethod
            def api_version():
                return engine.REQUIRED_SELECTOR_API_VERSION

            @staticmethod
            def version():
                return "2.0.0b2"

        assert engine._validate_native_api(BetaMatch()) is True
        assert engine.get_api_error() is None
        assert engine._validate_dna_api(DnaBetaMatch()) is True
        assert engine.get_dna_api_error() is None
        assert engine._validate_selector_api(SelectorBetaMatch()) is True
        assert engine.get_selector_api_error() is None

        assert engine._validate_native_api(WrongBeta()) is False
        assert "2.0.0b2" in (engine.get_api_error() or "")

        assert engine._validate_native_api(DevLeak()) is False
        assert "cannot load dev" in (engine.get_api_error() or "")

    def test_manifest_website_points_to_project_landing_page(self):
        manifest_path = Path(__file__).resolve().parent.parent / "blender_manifest.toml"
        text = manifest_path.read_text(encoding="utf-8")
        assert 'website = "https://mozi1924.com/MoziToolKit/"' in text


class TestLocalDiagnosticsAndOperator(unittest.TestCase):
    def test_sanitize_home_paths(self):
        from MoziToolKit.utils.diagnostics import sanitize_diagnostic_text

        assert "/Users/alice/" not in sanitize_diagnostic_text("/Users/alice/Documents/test")
        assert "alice" not in sanitize_diagnostic_text("C:\\\\Users\\\\alice\\\\AppData\\\\Local")

    def test_ring_buffer_and_copy_diagnostics_operator(self):
        from MoziToolKit.operators.op_diagnostics import MOZI_OT_copy_diagnostics
        from MoziToolKit.utils.diagnostics import (
            clear_recent_logs,
            collect_diagnostics_report,
            get_last_copied_diagnostics_report,
            get_recent_logs,
            install_diagnostics_log_handler,
        )

        install_diagnostics_log_handler()
        clear_recent_logs()

        test_logger = logging.getLogger("MoziToolKit.TestDiagnostics")
        test_logger.warning("Diagnostic sentinel warning under /Users/secretuser/mc")

        recent = get_recent_logs(limit=10)
        assert any("Diagnostic sentinel warning" in line for line in recent)
        assert all("secretuser" not in line for line in recent)

        report = collect_diagnostics_report(bpy.context)
        assert "MoziToolKit Diagnostic Report" in report
        assert "libmtk_py:" in report
        assert "libmtk_selector:" in report
        assert "Cache & Storage" in report
        assert "Diagnostic sentinel warning" in report
        assert "secretuser" not in report

        class OpRecorder:
            messages = []

            def report(self, level, msg):
                self.messages.append((set(level), str(msg)))

        op = OpRecorder()
        res = MOZI_OT_copy_diagnostics.execute(op, bpy.context)
        assert res == {"FINISHED"}
        assert "MoziToolKit Diagnostic Report" in get_last_copied_diagnostics_report()
        if not bpy.app.background:
            assert "MoziToolKit Diagnostic Report" in (bpy.context.window_manager.clipboard or "")
        assert any("INFO" in lvl for lvl, _ in op.messages)


class TestPublishCdnHelpers:
    def test_merge_and_rolling_beta_prune(self, tmp_path):
        from MoziToolKit.tools import publish_cdn

        # Build a minimal valid Blender extension archive and run real `server-generate`
        ext_dir = tmp_path / "ext"
        ext_dir.mkdir()
        (ext_dir / "blender_manifest.toml").write_text(
            'schema_version = "1.0.0"\n'
            'id = "mozitoolkit"\n'
            'version = "2.0.0-beta.4"\n'
            'name = "MoziToolKit"\n'
            'tagline = "Test"\n'
            'maintainer = "Mozi Arasaka"\n'
            'type = "add-on"\n'
            'blender_version_min = "4.2.0"\n'
            'license = ["SPDX:AGPL-3.0-or-later"]\n'
            'platforms = ["macos-arm64"]\n',
            encoding="utf-8",
        )
        (ext_dir / "__init__.py").write_text("def register(): pass\ndef unregister(): pass\n", encoding="utf-8")

        dist_dir = tmp_path / "dist"
        dist_dir.mkdir()
        zip_path = dist_dir / "mozitoolkit-2.0.0-beta.4-macos_arm64.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.write(ext_dir / "blender_manifest.toml", "blender_manifest.toml")
            zf.write(ext_dir / "__init__.py", "__init__.py")

        repo_data, zips = publish_cdn.generate_extension_index(
            dist_dir,
            version="2.0.0-beta.4",
            cdn_base="https://assets.mozi1924.com",
            prefix="mozitoolkit",
        )
        assert len(zips) == 1
        assert repo_data["data"][0]["archive_url"] == (
            "https://assets.mozi1924.com/mozitoolkit/releases/2.0.0-beta.4/"
            "mozitoolkit-2.0.0-beta.4-macos_arm64.zip"
        )

        existing = {
            "version": "v1",
            "blocklist": [],
            "data": [
                {
                    "id": "mozitoolkit",
                    "version": v,
                    "platforms": ["macos-arm64"],
                    "blender_version_min": "4.2.0",
                    "archive_url": f"https://assets.mozi1924.com/mozitoolkit/releases/{v}/mozitoolkit-{v}-macos_arm64.zip",
                }
                for v in ("2.0.0-beta.3", "2.0.0-beta.2", "2.0.0-beta.1")
            ]
            + [
                {
                    "id": "mozitoolkit",
                    "version": "1.9.0",
                    "platforms": ["macos-arm64"],
                    "blender_version_min": "4.0.0",
                    "blender_version_max": "4.2.0",
                    "archive_url": "https://assets.mozi1924.com/mozitoolkit/releases/1.9.0/mozitoolkit-1.9.0-macos_arm64.zip",
                }
            ],
        }
        merged, active_versions = publish_cdn.merge_and_prune_index(
            repo_data,
            existing,
            keep_betas=3,
            keep_releases=2,
        )
        # Overlapping older betas must NOT stay in index.json (Blender bl_pkg uses last-match-wins),
        # while non-overlapping legacy Blender ranges (blender_version_max="4.2.0") are preserved.
        assert active_versions == {"2.0.0-beta.4", "1.9.0"}
        assert [e["version"] for e in merged["data"]] == ["1.9.0", "2.0.0-beta.4"]

        # Verify directly against Blender's own bl_pkg parser that Blender resolves 2.0.0-beta.4.
        from bl_pkg import bl_extension_utils

        filter_params = bl_extension_utils.PkgManifest_FilterParams(
            platform="macos-arm64",
            blender_version=bpy.app.version,
            python_version=sys.version_info[:3],
        )
        parse_errors: list[Exception] = []
        parsed = bl_extension_utils.repository_parse_data_filtered(
            merged["data"],
            repo_directory=str(tmp_path),
            filter_params=filter_params,
            pkg_block_map={},
            error_fn=parse_errors.append,
        )
        assert not parse_errors, f"Blender bl_pkg rejected generated index.json: {parse_errors}"
        assert parsed["mozitoolkit"].version == "2.0.0-beta.4"

        # R2 archive retention stays decoupled from index.json and keeps the newest keep_betas=3 betas.
        r2_keys = [
            "mozitoolkit/releases/2.0.0-beta.1/mozitoolkit-2.0.0-beta.1-macos_arm64.zip",
            "mozitoolkit/releases/2.0.0-beta.2/mozitoolkit-2.0.0-beta.2-macos_arm64.zip",
            "mozitoolkit/releases/2.0.0-beta.3/mozitoolkit-2.0.0-beta.3-macos_arm64.zip",
            "mozitoolkit/releases/2.0.0-beta.4/mozitoolkit-2.0.0-beta.4-macos_arm64.zip",
            "mozitoolkit/releases/1.9.0/mozitoolkit-1.9.0-macos_arm64.zip",
            "mozitoolkit/index.json",
        ]
        retained = publish_cdn.select_retained_r2_versions(
            r2_keys,
            prefix="mozitoolkit",
            active_versions=active_versions,
            keep_betas=3,
            keep_releases=2,
        )
        assert retained == {"2.0.0-beta.4", "2.0.0-beta.3", "2.0.0-beta.2", "1.9.0"}
        stale = publish_cdn.find_stale_beta_keys(
            r2_keys,
            prefix="mozitoolkit",
            kept_versions=retained,
        )
        assert stale == ["mozitoolkit/releases/2.0.0-beta.1/mozitoolkit-2.0.0-beta.1-macos_arm64.zip"]

        # Ensure index.json forces edge ETag revalidation across Blender query-string variants.
        assert "no-cache" in publish_cdn.INDEX_CACHE_CONTROL
        assert "s-maxage=0" in publish_cdn.INDEX_CACHE_CONTROL
        assert "must-revalidate" in publish_cdn.INDEX_CACHE_CONTROL

    def test_merge_prevents_downgrade_and_promotes_stable_over_beta(self):
        from MoziToolKit.tools import publish_cdn

        def _entry(version: str, platform: str = "windows-x64") -> dict:
            return {
                "id": "mozitoolkit",
                "version": version,
                "platforms": [platform],
                "blender_version_min": "4.2.0",
                "archive_url": f"https://assets.mozi1924.com/mozitoolkit/releases/{version}/mozitoolkit-{version}-{platform}.zip",
            }

        existing_beta4 = {"version": "v1", "blocklist": [], "data": [_entry("2.0.0-beta.4")]}
        older_beta3 = {"version": "v1", "blocklist": [], "data": [_entry("2.0.0-beta.3")]}
        merged_no_downgrade, active = publish_cdn.merge_and_prune_index(older_beta3, existing_beta4)
        assert active == {"2.0.0-beta.4"}
        assert [e["version"] for e in merged_no_downgrade["data"]] == ["2.0.0-beta.4"]

        stable_200 = {"version": "v1", "blocklist": [], "data": [_entry("2.0.0")]}
        merged_stable, active_stable = publish_cdn.merge_and_prune_index(stable_200, existing_beta4)
        assert active_stable == {"2.0.0"}
        assert [e["version"] for e in merged_stable["data"]] == ["2.0.0"]

    def test_purge_cloudflare_urls_raises_on_unsuccessful_payload(self, monkeypatch):
        import urllib.request
        from io import BytesIO

        from MoziToolKit.tools import publish_cdn

        class _FakeResp:
            def __init__(self, body: bytes):
                self._buf = BytesIO(body)

            def read(self) -> bytes:
                return self._buf.read()

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        monkeypatch.setattr(
            urllib.request,
            "urlopen",
            lambda req, timeout=30: _FakeResp(b'{"success": false, "errors": [{"code": 1000}]}'),
        )
        try:
            publish_cdn.purge_cloudflare_urls(
                zone_id="zone123",
                api_token="tok",
                urls=["https://assets.mozi1924.com/mozitoolkit/index.json"],
            )
            raise AssertionError("Expected RuntimeError when Cloudflare returns success=false")
        except RuntimeError as exc:
            assert "unsuccessful" in str(exc)
