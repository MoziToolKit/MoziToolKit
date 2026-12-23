#!/usr/bin/env python3
"""
MoziToolKit Multi-Platform Build & Packaging Coordinator Script.

Coordinated features:
1. Locates the standalone `bext` CLI (`arasaka-ltd/bext-rs`, 1:1 with Blender extension CLI).
2. Version-isolates bundled native Rust wheels (`libmtk_py`, `libmtk_blender_dna`, `libmtk_selector`)
   for lock-free in-place Windows/POSIX updates.
3. Synchronizes `blender_manifest.toml` wheels list and writes `build_info.json`.
4. Validates manifest via `bext validate`.
5. Builds per-platform extension packages via `bext build --split-platforms`.
"""

import argparse
import base64
import csv
import glob
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

try:
    import tomllib
except ImportError:
    tomllib = None

# Windows consoles/pipes default to the legacy ANSI code page, which cannot
# encode the emoji progress output. Force UTF-8 so build logs never crash.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")


# External dependencies for MoziToolKit are provided entirely by the native Rust wheels.


def extract_base_version(raw_version: str) -> str:
    """Return the X.Y.Z base version from a SemVer/PEP 440 version string."""
    base = raw_version.strip().split("-", 1)[0].split("+", 1)[0]
    m = re.match(r"^(\d+\.\d+\.\d+)", base)
    if not m:
        raise ValueError(f"Invalid version format {raw_version!r}; expected X.Y.Z prefix")
    return m.group(1)


def read_wheel_package_version(wheel_path: Path) -> str:
    """Extract the authoritative Version from a wheel's *.dist-info/METADATA."""
    try:
        with zipfile.ZipFile(wheel_path, "r") as zf:
            for name in zf.namelist():
                if name.endswith(".dist-info/METADATA") and name.count("/") == 1:
                    text = zf.read(name).decode("utf-8", errors="replace")
                    for line in text.splitlines():
                        if line.startswith("Version:"):
                            return line.split(":", 1)[1].strip()
    except Exception:
        pass
    parts = wheel_path.stem.split("-")
    if len(parts) >= 2:
        return parts[1]
    raise RuntimeError(f"Cannot determine wheel version for {wheel_path.name}")


NATIVE_WHEEL_DISTRIBUTIONS = (
    "libmtk_py",
    "libmtk_blender_dna",
    "libmtk_selector",
)


def isolated_package_name(dist_name: str, version: str) -> str:
    """Return the version-isolated top-level package directory name for a native wheel.

    Must stay 100% identical to ``bridge.engine_lifecycle.isolated_package_name``.
    """
    norm_dist = re.sub(r"[-_.]+", "_", dist_name.strip().lower())
    ver_tag = re.sub(r"[^0-9A-Za-z]+", "_", str(version or "").strip()).strip("_")
    if not ver_tag:
        return norm_dist
    return f"_{norm_dist}_{ver_tag}"


def _copy_zipinfo(src: zipfile.ZipInfo, new_filename: str) -> zipfile.ZipInfo:
    dst = zipfile.ZipInfo(new_filename, date_time=src.date_time)
    dst.compress_type = src.compress_type
    dst.create_system = src.create_system
    dst.external_attr = src.external_attr
    dst.internal_attr = src.internal_attr
    dst.flag_bits = src.flag_bits & ~0x08  # clear data-descriptor bit when rewriting
    dst.comment = src.comment
    return dst


def isolate_native_wheel(wheel_path: Path, dist_name: str) -> bool:
    """Rewrite a native wheel in-place so its top-level package is version-isolated.

    Renames ``<dist_name>/...`` -> ``_<dist_name>_<sanitized_version>/...`` and
    regenerates ``*.dist-info/RECORD`` with valid PEP 427 SHA-256 digests.
    Idempotent: returns False if the wheel is already isolated.
    """
    version = read_wheel_package_version(wheel_path)
    target_pkg = isolated_package_name(dist_name, version)
    src_prefix = f"{dist_name}/"
    dst_prefix = f"{target_pkg}/"

    with zipfile.ZipFile(wheel_path, "r") as zin:
        infos = zin.infolist()
        names = [info.filename for info in infos]
        has_src = any(name.startswith(src_prefix) for name in names)
        has_dst = any(name.startswith(dst_prefix) for name in names)
        if has_dst and not has_src:
            return False
        if not has_src:
            raise RuntimeError(
                f"Cannot isolate {wheel_path.name}: expected top-level '{src_prefix}' "
                f"or '{dst_prefix}', found {sorted({n.split('/', 1)[0] for n in names})}"
            )

        record_info_orig: zipfile.ZipInfo | None = None
        for info in infos:
            if info.filename.endswith(".dist-info/RECORD") and info.filename.count("/") == 1:
                record_info_orig = info
                break
        if record_info_orig is None:
            raise RuntimeError(f"Cannot isolate {wheel_path.name}: missing *.dist-info/RECORD")

        tmp_path = wheel_path.with_suffix(".whl.tmp")
        records: list[tuple[str, str, str]] = []
        try:
            with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zout:
                for info in infos:
                    if info.filename == record_info_orig.filename:
                        continue
                    data = zin.read(info.filename)
                    new_name = (
                        dst_prefix + info.filename[len(src_prefix):]
                        if info.filename.startswith(src_prefix)
                        else info.filename
                    )
                    zout.writestr(_copy_zipinfo(info, new_name), data)
                    if not new_name.endswith("/"):
                        digest = (
                            base64.urlsafe_b64encode(hashlib.sha256(data).digest())
                            .rstrip(b"=")
                            .decode("ascii")
                        )
                        records.append((new_name, f"sha256={digest}", str(len(data))))

                records.append((record_info_orig.filename, "", ""))
                buf = io.StringIO()
                writer = csv.writer(buf, delimiter=",", quotechar='"', lineterminator="\n")
                writer.writerows(records)
                zout.writestr(
                    _copy_zipinfo(record_info_orig, record_info_orig.filename),
                    buf.getvalue().encode("utf-8"),
                )
        except Exception:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            raise

    # Replace after `zin` is closed so Windows never hits WinError 5 on the open wheel handle.
    try:
        os.replace(tmp_path, wheel_path)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise

    return True


def isolate_native_wheels(wheels_dir: Path) -> int:
    """Version-isolate all bundled MoziToolKit native wheels in ``wheels_dir``."""
    if not wheels_dir.is_dir():
        return 0
    rewritten = 0
    for whl in sorted(wheels_dir.glob("*.whl")):
        lower = whl.name.lower()
        for dist in NATIVE_WHEEL_DISTRIBUTIONS:
            if lower.startswith(dist + "-"):
                if isolate_native_wheel(whl, dist):
                    rewritten += 1
                break
    if rewritten:
        print(f"🔒 Version-isolated {rewritten} native wheel(s) for lock-free Windows updates.")
    return rewritten


def resolve_bundled_native_versions(wheels_dir: Path) -> dict[str, str]:
    """Verify bundled native wheels have consistent versions and return {dist: version}."""
    wheels = sorted(wheels_dir.glob("*.whl")) if wheels_dir.exists() else []
    versions_by_dist: dict[str, set[str]] = {
        "libmtk_py": set(),
        "libmtk_blender_dna": set(),
        "libmtk_selector": set(),
    }
    for whl in wheels:
        lower = whl.name.lower()
        for dist in versions_by_dist:
            if lower.startswith(dist + "-"):
                versions_by_dist[dist].add(read_wheel_package_version(whl))

    resolved: dict[str, str] = {}
    for dist, found in versions_by_dist.items():
        if len(found) > 1:
            raise RuntimeError(
                f"Inconsistent {dist} wheel versions in {wheels_dir}: {sorted(found)}. "
                "Re-run with --clean-wheels so every platform bundles the same build."
            )
        if len(found) == 1:
            resolved[dist] = next(iter(found))
    return resolved


def set_manifest_version(project_dir: Path, new_version: str) -> None:
    """Update the top-level version field in blender_manifest.toml."""
    manifest_path = project_dir / "blender_manifest.toml"
    content = manifest_path.read_text(encoding="utf-8")
    new_content, count = re.subn(
        r'^(\s*version\s*=\s*)"[^"]+"',
        rf'\1"{new_version}"',
        content,
        count=1,
        flags=re.MULTILINE,
    )
    if count != 1:
        raise RuntimeError(f"Could not update top-level version in {manifest_path}")
    if new_content != content:
        manifest_path.write_text(new_content, encoding="utf-8")


def write_build_info(
    project_dir: Path,
    *,
    channel: str,
    addon_version: str,
    native_versions: dict[str, str],
) -> Path:
    """Write build_info.json into project_dir so Blender packages embed build metadata."""
    payload = {
        "schema_version": 1,
        "channel": channel,
        "addon_version": addon_version,
        "libmtk_py_version": native_versions.get("libmtk_py", ""),
        "libmtk_blender_dna_version": native_versions.get("libmtk_blender_dna", ""),
        "libmtk_selector_version": native_versions.get("libmtk_selector", ""),
    }
    out_path = project_dir / "build_info.json"
    out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return out_path


def find_bext_binary(explicit: str = "") -> str | None:
    """Locate the `bext` CLI executable (`arasaka-ltd/bext-rs`)."""
    candidates: list[str] = []
    if explicit:
        candidates.append(explicit)
    env_bin = os.environ.get("BEXT_BIN", "").strip()
    if env_bin:
        candidates.append(env_bin)

    which_bin = shutil.which("bext")
    if which_bin:
        candidates.append(which_bin)

    exe_name = "bext.exe" if os.name == "nt" else "bext"
    project_root = Path(__file__).resolve().parent
    for profile in ("release", "debug"):
        local_dev = project_root.parent / "bext-rs" / "target" / profile / exe_name
        candidates.append(str(local_dev))

    for cand in candidates:
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def parse_manifest(project_dir: str):
    """Extract extension metadata, supported platforms, and wheels list."""
    manifest_path = os.path.join(project_dir, "blender_manifest.toml")
    ext_id = None
    ext_version = None
    platforms = []
    wheels = []

    if os.path.exists(manifest_path):
        if tomllib:
            try:
                with open(manifest_path, "rb") as f:
                    data = tomllib.load(f)
                    ext_id = data.get("id")
                    ext_version = data.get("version")
                    platforms = data.get("platforms", [])
                    wheels = data.get("wheels", [])
            except Exception as e:
                print(f"[Warning] Failed to parse {manifest_path} with tomllib: {e}")

        if not ext_id or not ext_version:
            with open(manifest_path, "r", encoding="utf-8") as f:
                content = f.read()
                id_match = re.search(r'id\s*=\s*"([^"]+)"', content)
                version_match = re.search(r'version\s*=\s*"([^"]+)"', content)
                if id_match:
                    ext_id = id_match.group(1)
                if version_match:
                    ext_version = version_match.group(1)

    platforms = platforms or [
        "windows-x64",
        "windows-arm64",
        "macos-arm64",
        "macos-x64",
        "linux-x64",
        "linux-arm64",
    ]
    return ext_id, ext_version, platforms, wheels


def sync_manifest_wheels(project_dir: Path, wheels_dir: Path) -> list[str]:
    """
    Ensure blender_manifest.toml has an up-to-date `wheels = [...]` array matching all wheels in `wheels/`.
    Preserves multi-platform wheel declarations across cross-development environments (e.g. Linux and macOS).
    """
    manifest_path = project_dir / "blender_manifest.toml"
    if not manifest_path.exists():
        return []

    with open(manifest_path, "r", encoding="utf-8") as f:
        content = f.read()

    # Scan wheels currently present on disk in wheels/
    active_wheels = set()
    if wheels_dir.exists():
        for whl in wheels_dir.glob("*.whl"):
            active_wheels.add(f"./wheels/{whl.name}")

    relative_wheels = sorted(list(active_wheels))
    if not relative_wheels:
        wheels_toml_block = "# wheels = []"
    else:
        wheels_toml_block = "wheels = [\n" + "".join(f'  "{w}",\n' for w in relative_wheels) + "]"

    pattern = r"^[ \t]*#?[ \t]*wheels\s*=\s*\[[^\]]*\]"
    if re.search(pattern, content, flags=re.MULTILINE | re.DOTALL):
        new_content = re.sub(pattern, wheels_toml_block, content, flags=re.MULTILINE | re.DOTALL)
    else:
        new_content = content + f"\n# Bundled Python Wheels\n{wheels_toml_block}\n"

    if new_content != content:
        with open(manifest_path, "w", encoding="utf-8") as f:
            f.write(new_content)
        print(f"📝 Synchronized {len(relative_wheels)} wheels in {manifest_path.name}")

    return relative_wheels


def is_wheel_for_platform(whl_name: str, platform_id: str) -> bool:
    """Determine if a wheel file belongs to a given platform id."""
    name = whl_name.lower()
    if "py3-none-any" in name:
        return True

    if platform_id == "macos-arm64":
        return "macosx" in name and ("arm64" in name or "universal2" in name)
    elif platform_id == "macos-x64":
        return "macosx" in name and ("x86_64" in name or "universal2" in name)
    elif platform_id == "windows-x64":
        return "win_amd64" in name
    elif platform_id == "windows-arm64":
        return "win_arm64" in name
    elif platform_id == "linux-x64":
        return ("manylinux" in name or "linux" in name) and "x86_64" in name
    elif platform_id == "linux-arm64":
        return ("manylinux" in name or "linux" in name) and ("aarch64" in name or "arm64" in name)
    return False


def validate_native_wheels(wheels_dir: Path, platforms: list[str]) -> list[str]:
    """Return missing (platform, distribution) native wheel pairs.

    The extension needs the core (`libmtk_py`), the standalone Blender
    raw-memory adapter (`libmtk_blender_dna`), and the 3D Save Selector
    (`libmtk_selector`) for each platform.
    """
    wheels = sorted(wheels_dir.glob("*.whl")) if wheels_dir.exists() else []
    distributions = ("libmtk_py", "libmtk_blender_dna", "libmtk_selector")
    missing: list[str] = []
    for platform_id in platforms:
        for distribution in distributions:
            candidates = [
                w for w in wheels if w.name.lower().startswith(distribution)
            ]
            if not any(is_wheel_for_platform(w.name, platform_id) for w in candidates):
                missing.append(f"{platform_id}/{distribution}")
    return missing


def verify_output_packages(
    output_dir: Path,
    ext_id: str,
    ext_version: str,
    platforms: list[str],
    expected_build_info: dict | None = None,
) -> list[str]:
    """Verify that every produced platform zip contains native wheels and matching build_info.json."""
    problems: list[str] = []
    for platform_id in platforms:
        zip_name = f"{ext_id}-{ext_version}-{platform_id.replace('-', '_')}.zip"
        zip_path = output_dir / zip_name
        if not zip_path.exists():
            problems.append(f"{platform_id}: missing package {zip_name}")
            continue
        try:
            with zipfile.ZipFile(zip_path, "r") as zf:
                names = zf.namelist()
                bundled = [
                    os.path.basename(n)
                    for n in names
                    if n.startswith("wheels/") and n.endswith(".whl")
                ]
                if expected_build_info is not None:
                    if "build_info.json" not in names:
                        problems.append(f"{platform_id}: {zip_name} is missing build_info.json")
                    else:
                        packaged_info = json.loads(zf.read("build_info.json").decode("utf-8"))
                        if packaged_info != expected_build_info:
                            problems.append(
                                f"{platform_id}: {zip_name} build_info.json mismatch "
                                f"(got {packaged_info}, expected {expected_build_info})"
                            )
                for distribution in NATIVE_WHEEL_DISTRIBUTIONS:
                    matched_wheels = [
                        n
                        for n in names
                        if n.startswith("wheels/")
                        and n.endswith(".whl")
                        and os.path.basename(n).lower().startswith(distribution + "-")
                        and is_wheel_for_platform(os.path.basename(n), platform_id)
                    ]
                    if not matched_wheels:
                        problems.append(
                            f"{platform_id}: {zip_name} has no matching {distribution} wheel "
                            f"(bundled={bundled or 'none'})"
                        )
                        continue
                    for whl_member in matched_wheels:
                        whl_bytes = zf.read(whl_member)
                        with zipfile.ZipFile(io.BytesIO(whl_bytes), "r") as wzh:
                            w_names = wzh.namelist()
                            w_ver = ""
                            for wn in w_names:
                                if wn.endswith(".dist-info/METADATA") and wn.count("/") == 1:
                                    for line in wzh.read(wn).decode("utf-8", errors="replace").splitlines():
                                        if line.startswith("Version:"):
                                            w_ver = line.split(":", 1)[1].strip()
                                            break
                                    break
                            expected_pkg = isolated_package_name(distribution, w_ver)
                            if any(wn.startswith(f"{distribution}/") for wn in w_names):
                                problems.append(
                                    f"{platform_id}: {os.path.basename(whl_member)} contains "
                                    f"unisolated '{distribution}/' package (expected '{expected_pkg}/')"
                                )
                            elif not any(wn.startswith(f"{expected_pkg}/") for wn in w_names):
                                problems.append(
                                    f"{platform_id}: {os.path.basename(whl_member)} is missing "
                                    f"version-isolated '{expected_pkg}/' package"
                                )
        except Exception as e:
            problems.append(f"{platform_id}: cannot inspect {zip_name}: {e}")
            continue
    return problems


def summarize_output(output_dir: str):
    """Print detailed summary of all generated packages in output_dir."""
    zips = sorted(glob.glob(os.path.join(output_dir, "*.zip")))
    if not zips:
        print("⚠️ No output packages found.")
        return

    print("\n" + "=" * 78)
    print(" 🎉 BUILD & PACKAGING COMPLETE - ARTIFACTS SUMMARY")
    print("=" * 78)
    for zpath in zips:
        fname = os.path.basename(zpath)
        size_mb = os.path.getsize(zpath) / (1024 * 1024)
        print(f"\n📦 File: {fname} ({size_mb:.2f} MB)")
        try:
            with zipfile.ZipFile(zpath, "r") as zf:
                bundled_wheels = [n for n in zf.namelist() if n.startswith("wheels/") and n.endswith(".whl")]
                print(f"   Bundled Wheels ({len(bundled_wheels)}):")
                for w in bundled_wheels:
                    print(f"     - {os.path.basename(w)}")
        except Exception:
            pass
    print("\n" + "=" * 78 + "\n")


def main():
    parser = argparse.ArgumentParser(description="MoziToolKit Multi-Platform Build & Dependency Coordinator.")
    parser.add_argument("-o", "--output-dir", default="dist", help="Output directory for build artifacts (default: dist)")
    parser.add_argument("--bext", default="", help="Path to custom `bext` executable (arasaka-ltd/bext-rs)")
    parser.add_argument("--build-libmtk", action="store_true", help="Compile and copy native libmtk_py wheel from libmozitoolkit")
    parser.add_argument("--clean-wheels", action="store_true", help="Clean wheels directory before fetching")
    parser.add_argument("--split-platforms", action="store_true", default=True, help="Build separate packages per platform (default: True)")
    parser.add_argument("--universal", action="store_true", help="Also build universal package containing all wheels")
    parser.add_argument("--validate-only", action="store_true", help="Validate manifest only without building")
    parser.add_argument(
        "--fetch-wheels",
        nargs="?",
        const="latest",
        default=None,
        help="Fetch precompiled native wheels from libmozitoolkit release via `bext fetch-wheels` (default: latest, or pass ci-latest/<tag>)",
    )
    parser.add_argument(
        "--allow-missing-wheels",
        action="store_true",
        help="Development only: allow packaging platforms without a matching libmtk_py wheel",
    )
    parser.add_argument(
        "--channel",
        choices=("auto", "dev", "beta", "release"),
        default="auto",
        help="Build channel: 'dev' stamps <base>-dev.<unix_ts>, 'beta' stamps <base>-beta.<n> (aligning to <base>b<n> wheels), 'release' enforces <base> alignment (default: auto)",
    )
    parser.add_argument(
        "--timestamp",
        type=int,
        default=None,
        help="Override unix timestamp when building on the 'dev' channel",
    )
    parser.add_argument(
        "--beta-number",
        type=int,
        default=None,
        help="Positive prerelease number when building on the 'beta' channel (e.g. 1 -> <base>-beta.1)",
    )
    args = parser.parse_args()

    project_dir = Path(__file__).parent.resolve()
    wheels_dir = project_dir / "wheels"
    output_dir = Path(project_dir / args.output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    manifest_path = project_dir / "blender_manifest.toml"
    original_manifest_text = manifest_path.read_text(encoding="utf-8") if manifest_path.exists() else None
    build_info_path: Path | None = None

    ext_id, manifest_version, platforms, _ = parse_manifest(str(project_dir))
    bext_bin = find_bext_binary(args.bext)

    print("=" * 78)
    print(f" 🚀 MoziToolKit Build Coordinator: {ext_id} v{manifest_version}")
    print("=" * 78)

    if not bext_bin:
        print(
            "❌ `bext` CLI not found in PATH, BEXT_BIN, or ../bext-rs/target/{release,debug}/bext.\n"
            "   Install a prebuilt binary from https://github.com/arasaka-ltd/bext-rs/releases "
            "or run `(cd ../bext-rs && cargo build --release)`."
        )
        sys.exit(1)
    print(f" Extension CLI: {bext_bin}")

    try:
        # Step 0: Optionally compile libmtk_py wheel from libmozitoolkit
        if args.build_libmtk:
            libmtk_script = project_dir.parent / "libmozitoolkit" / "tools" / "build_wheels.py"
            if libmtk_script.exists():
                print("\n🦀 Compiling libmtk_py wheel from libmozitoolkit...")
                build_cmd = [sys.executable, str(libmtk_script), "--copy-to-mozitoolkit"]
                if args.channel in ("dev", "beta", "release"):
                    build_cmd.extend(["--channel", args.channel])
                if args.timestamp is not None:
                    build_cmd.extend(["--timestamp", str(args.timestamp)])
                if args.beta_number is not None:
                    build_cmd.extend(["--beta-number", str(args.beta_number)])
                res = subprocess.run(build_cmd, check=False)
                if res.returncode != 0:
                    print("❌ Failed compiling libmtk_py wheel!")
                    sys.exit(res.returncode)
            else:
                print(f"⚠️ libmozitoolkit build script not found at: {libmtk_script}")

        # Step 0b: Optionally fetch precompiled wheels from libmozitoolkit release via `bext`
        if args.fetch_wheels:
            print(f"\n🌐 Fetching precompiled wheels from libmozitoolkit ({args.fetch_wheels}) via bext...")
            fetch_cmd = [
                bext_bin,
                "fetch-wheels",
                "--github-repo",
                "MoziToolKit/libmozitoolkit",
                "--release",
                args.fetch_wheels,
                "--dist",
                ",".join(NATIVE_WHEEL_DISTRIBUTIONS),
                "--platforms",
                "manifest",
                "--out-dir",
                str(wheels_dir),
                "--manifest",
                str(manifest_path),
            ]
            if args.fetch_wheels == "latest":
                fetch_cmd.extend(["--fallback-release", "ci-latest"])
            if args.clean_wheels:
                fetch_cmd.append("--clean")
            res = subprocess.run(fetch_cmd, check=False)
            if res.returncode != 0:
                print("❌ Failed fetching native wheels!")
                sys.exit(res.returncode)

        # Step 1: Version-isolate native wheels, synchronize Manifest wheels list & resolve channel/version
        if not args.validate_only:
            isolate_native_wheels(wheels_dir)
        sync_manifest_wheels(project_dir, wheels_dir)
        native_versions = resolve_bundled_native_versions(wheels_dir) if not args.validate_only else {}

        base_version = extract_base_version(manifest_version or "2.0.0")
        if args.channel == "auto":
            if (manifest_version and "-dev." in manifest_version) or any(
                "dev" in v.lower() for v in native_versions.values()
            ):
                channel = "dev"
            elif (manifest_version and re.fullmatch(r"\d+\.\d+\.\d+-beta\.[1-9]\d*", manifest_version)) or any(
                re.fullmatch(r"\d+\.\d+\.\d+b[1-9]\d*", v) for v in native_versions.values()
            ):
                channel = "beta"
            else:
                channel = "release"
        else:
            channel = args.channel

        if channel == "dev":
            if args.timestamp is not None:
                if args.timestamp <= 0:
                    print(f"❌ --timestamp must be a positive integer, got {args.timestamp}")
                    sys.exit(1)
                ts = args.timestamp
            elif manifest_version and re.fullmatch(r"\d+\.\d+\.\d+-dev\.\d+", manifest_version) and args.channel == "auto":
                ts = int(manifest_version.split("-dev.", 1)[1])
            else:
                ts = int(time.time())
            ext_version = f"{base_version}-dev.{ts}"
        elif channel == "beta":
            if args.beta_number is not None:
                if args.beta_number <= 0:
                    print(f"❌ --beta-number must be a positive integer, got {args.beta_number}")
                    sys.exit(1)
                beta_num = int(args.beta_number)
            elif manifest_version and re.fullmatch(r"\d+\.\d+\.\d+-beta\.([1-9]\d*)", manifest_version):
                beta_num = int(manifest_version.split("-beta.", 1)[1])
            else:
                wheel_beta_nums = {
                    int(m.group(1))
                    for v in native_versions.values()
                    if (m := re.fullmatch(r"\d+\.\d+\.\d+b([1-9]\d*)", v))
                }
                if len(wheel_beta_nums) == 1:
                    beta_num = next(iter(wheel_beta_nums))
                else:
                    print(
                        "❌ Beta channel requires --beta-number N (or a '<base>-beta.N' manifest / '<base>bN' wheel)"
                    )
                    sys.exit(1)
            ext_version = f"{base_version}-beta.{beta_num}"
        else:
            ext_version = base_version

        if not args.validate_only:
            if channel == "beta":
                expected_beta_wheel = f"{base_version}b{beta_num}"
                for dist, ver in native_versions.items():
                    if ver != expected_beta_wheel:
                        print(
                            f"❌ Beta channel requires aligned prerelease wheel: "
                            f"{dist} wheel is {ver!r}, expected {expected_beta_wheel!r} (for addon {ext_version!r})"
                        )
                        sys.exit(1)
            elif channel == "release":
                if "dev" in ext_version.lower() or "beta" in ext_version.lower():
                    print(f"❌ Release channel forbids prerelease suffix in addon version: {ext_version}")
                    sys.exit(1)
                for dist, ver in native_versions.items():
                    if ver != ext_version:
                        print(
                            f"❌ Release channel requires exact version alignment: "
                            f"{dist} wheel is {ver!r}, expected {ext_version!r}"
                        )
                        sys.exit(1)
            set_manifest_version(project_dir, ext_version)
            build_info_path = write_build_info(
                project_dir,
                channel=channel,
                addon_version=ext_version,
                native_versions=native_versions,
            )
            expected_build_info = json.loads(build_info_path.read_text(encoding="utf-8"))
            print(
                f"🏷️  Build Channel: {channel} | Addon: {ext_version} | "
                f"libmtk_py: {native_versions.get('libmtk_py', 'none')} | "
                f"dna: {native_versions.get('libmtk_blender_dna', 'none')} | "
                f"selector: {native_versions.get('libmtk_selector', 'none')}"
            )
        else:
            expected_build_info = None

        # Step 2b: Every declared platform must have a native libmtk_py wheel.
        # --validate-only intentionally checks the manifest only; wheel completeness is
        # a packaging gate because a source checkout has no generated wheels.
        if not args.validate_only:
            missing_wheels = validate_native_wheels(wheels_dir, platforms)
            if missing_wheels:
                message = (
                    "No matching native wheel for declared platform(s): "
                    + ", ".join(missing_wheels)
                )
                if args.allow_missing_wheels:
                    print(f"⚠️ {message} (allowed by --allow-missing-wheels)")
                else:
                    print(f"❌ {message}")
                    print(
                        "   Put libmtk_py + libmtk_blender_dna + libmtk_selector wheels into MoziToolKit/wheels/ before packaging. "
                        "Use --build-libmtk for the host platform, or let the release workflow "
                        "download the cross-platform wheel artifacts."
                    )
                    sys.exit(1)

        # Step 3: Validate Extension via `bext`
        print("🔍 Validating Blender Extension manifest via bext...")
        val_cmd = [bext_bin, "validate", "."]
        val_res = subprocess.run(val_cmd, cwd=str(project_dir))
        if val_res.returncode != 0:
            print("❌ Extension validation failed!")
            sys.exit(val_res.returncode)
        print("✅ Extension manifest is valid.\n")

        if args.validate_only:
            print("🏁 Validation completed successfully.")
            return

        # Step 4: Build Split-Platform Packages via `bext`
        print("🔨 Building extension packages via bext...")
        build_cmd = [
            bext_bin,
            "build",
            "--source-dir",
            str(project_dir),
            "--output-dir",
            str(output_dir),
        ]
        if args.split_platforms:
            build_cmd.append("--split-platforms")

        res = subprocess.run(build_cmd, cwd=str(project_dir))
        if res.returncode != 0:
            print("❌ Extension packaging failed!")
            sys.exit(res.returncode)

        if args.universal:
            print("🔨 Building universal package via bext...")
            uni_cmd = [
                bext_bin,
                "build",
                "--source-dir",
                str(project_dir),
                "--output-dir",
                str(output_dir),
            ]
            uni_res = subprocess.run(uni_cmd, cwd=str(project_dir))
            if uni_res.returncode != 0:
                print("❌ Universal extension packaging failed!")
                sys.exit(uni_res.returncode)

        # Step 5: Summary
        summarize_output(str(output_dir))

        # Step 6: Fail the build if any platform zip is missing its native wheel.
        if not args.allow_missing_wheels:
            package_problems = verify_output_packages(
                output_dir,
                ext_id,
                ext_version,
                platforms,
                expected_build_info=expected_build_info,
            )
            if package_problems:
                print("❌ Output package validation failed:")
                for problem in package_problems:
                    print(f"   - {problem}")
                sys.exit(1)
            print("✅ Every platform package contains matching native wheels and build_info.json.")
    finally:
        if build_info_path is not None and build_info_path.exists():
            build_info_path.unlink()
        if original_manifest_text is not None and manifest_path.exists():
            manifest_path.write_text(original_manifest_text, encoding="utf-8")


if __name__ == "__main__":
    main()
