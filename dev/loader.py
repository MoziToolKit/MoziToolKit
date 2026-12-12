"""
MoziToolKit Development Loader.
Dynamically resolves and mounts local development native libraries (libmtk_py)
without requiring extension wheel installations.
"""

import os
import sys
import platform
from pathlib import Path

DEV_DIR = Path(__file__).parent.resolve()
DEV_LIB_DIR = DEV_DIR / "lib"
DEV_BIN_DIR = DEV_DIR / "bin"
TOOLKIT_ROOT = DEV_DIR.parent.resolve()
RUST_ROOT = TOOLKIT_ROOT.parent / "libmozitoolkit"
SELECTOR_PY_DIR = RUST_ROOT / "crates" / "mtk-selector" / "python"


def _ensure_module_binary(module_name: str) -> Path | None:
    DEV_LIB_DIR.mkdir(parents=True, exist_ok=True)
    is_windows = platform.system() == "Windows"
    target_names = [f"{module_name}.pyd"] if is_windows else [f"{module_name}.so", f"{module_name}.abi3.so"]

    # 1. Check existing in dev/lib/
    for name in target_names:
        candidate = DEV_LIB_DIR / name
        if candidate.exists():
            return candidate

    # 2. Check rust workspace target/release/
    rust_release_dir = RUST_ROOT / "target" / "release"
    rust_candidates = [
        rust_release_dir / f"{module_name}.so",
        rust_release_dir / f"lib{module_name}.so",
        rust_release_dir / f"{module_name}.dylib",
        rust_release_dir / f"lib{module_name}.dylib",
        rust_release_dir / f"{module_name}.dll",
        rust_release_dir / f"{module_name}.pyd",
    ]

    for rust_bin in rust_candidates:
        if rust_bin.exists():
            dest_name = f"{module_name}.pyd" if is_windows else f"{module_name}.so"
            dest = DEV_LIB_DIR / dest_name
            try:
                if dest.is_symlink() or dest.exists():
                    dest.unlink()
                dest.symlink_to(rust_bin.resolve())
                return dest
            except OSError:
                try:
                    import shutil
                    shutil.copy2(rust_bin, dest)
                    return dest
                except Exception:
                    pass
    return None


def ensure_dev_binary() -> Path | None:
    """
    Locates or symlinks the unified native libmtk_py shared library for development.
    Returns the path to the resolved libmtk_py .so / .pyd if found.
    """
    return _ensure_module_binary("libmtk_py")


def ensure_dna_binary() -> Path | None:
    """Locates or symlinks the standalone Blender DNA adapter library."""
    return _ensure_module_binary("libmtk_blender_dna")


def ensure_selector_binary() -> Path | None:
    """Locates or symlinks the standalone `mtk-selector` 3D Save Selector binary."""
    exe_name = "mtk-selector.exe" if platform.system() == "Windows" else "mtk-selector"
    DEV_BIN_DIR.mkdir(parents=True, exist_ok=True)
    dest = DEV_BIN_DIR / exe_name
    if dest.exists():
        return dest

    for rust_bin in (
        RUST_ROOT / "target" / "release" / exe_name,
        RUST_ROOT / "target" / "debug" / exe_name,
    ):
        if rust_bin.is_file():
            try:
                if dest.is_symlink() or dest.exists():
                    dest.unlink()
                dest.symlink_to(rust_bin.resolve())
                return dest
            except OSError:
                try:
                    import shutil
                    shutil.copy2(rust_bin, dest)
                    return dest
                except Exception:
                    pass
    return None


def reload_dev_binary() -> bool:
    """
    Forces hot-reloading of the latest compiled Rust binary into running Python process.
    Bypasses OS dlopen inode/path caching by creating timestamped version files.
    """
    rust_release_dir = RUST_ROOT / "target" / "release"
    rust_candidates = [
        rust_release_dir / "liblibmtk_py.so",
        rust_release_dir / "libmtk_py.so",
        rust_release_dir / "liblibmtk_py.dylib",
        rust_release_dir / "libmtk_py.dylib",
        rust_release_dir / "liblibmtk_py.dll",
        rust_release_dir / "libmtk_py.dll",
        rust_release_dir / "libmtk_py.pyd",
    ]
    rust_bin = next((p for p in rust_candidates if p.exists()), None)
    if not rust_bin:
        return False

    import shutil
    import importlib.machinery
    mtime = int(rust_bin.stat().st_mtime)
    # CPython only imports extension modules named ``*.pyd`` on Windows, while
    # cargo emits ``*.dll``; normalise the timestamped hot-reload copy.
    ext = ".pyd" if rust_bin.suffix in (".pyd", ".dll") else ".so"
    dest = DEV_LIB_DIR / f"libmtk_py_hot_{mtime}{ext}"
    if not dest.exists():
        shutil.copy2(rust_bin, dest)

    try:
        loader = importlib.machinery.ExtensionFileLoader("libmtk_py", str(dest))
        spec = importlib.machinery.ModuleSpec(name="libmtk_py", loader=loader, origin=str(dest))
        mod = loader.create_module(spec)
        loader.exec_module(mod)
        try:
            from ..bridge import engine
            if not engine._validate_native_api(mod):
                return False
            sys.modules["libmtk_py"] = mod
            engine._libmtk = mod
        except Exception:
            sys.modules["libmtk_py"] = mod
        try:
            from ..bridge.assets import invalidate_asset_cache_memory
            invalidate_asset_cache_memory()
        except Exception:
            pass
        try:
            from ..bridge.world import reset_shared_face_culler
            reset_shared_face_culler()
        except Exception:
            pass
        for stale_hot in DEV_LIB_DIR.glob("libmtk_py_hot_*"):
            if stale_hot == dest:
                continue
            try:
                stale_hot.unlink()
            except OSError:
                pass
        return True
    except Exception:
        return False


def setup_dev_environment() -> bool:
    """
    Ensures dev/lib and dev selector Python sources are added to sys.path so
    libmtk_py, libmtk_blender_dna, and libmtk_selector are importable.
    Returns True if libmtk_py is successfully available.
    """
    dev_bin = ensure_dev_binary()
    ensure_dna_binary()
    selector_bin = ensure_selector_binary()
    if dev_bin and str(DEV_LIB_DIR) not in sys.path:
        sys.path.insert(0, str(DEV_LIB_DIR))
    if SELECTOR_PY_DIR.is_dir() and str(SELECTOR_PY_DIR) not in sys.path:
        sys.path.insert(0, str(SELECTOR_PY_DIR))
    if selector_bin is not None:
        os.environ.setdefault("MTK_SELECTOR_BIN", str(selector_bin))

    try:
        import libmtk_py  # noqa: F401
        return True
    except ImportError:
        return False


def get_engine_status() -> dict:
    """
    Inspects active libmtk_py runtime state, build origin, and capabilities.
    """
    info = {
        "available": False,
        "mode": "Not Found",
        "path": "None",
        "version": "Unknown",
        "is_dev": False,
    }

    try:
        import libmtk_py
        info["available"] = True
        info["version"] = getattr(libmtk_py, "version", lambda: "Unknown")()
        mod_file = getattr(libmtk_py, "__file__", "")
        info["path"] = mod_file

        if str(DEV_LIB_DIR) in mod_file or "target/release" in mod_file:
            info["mode"] = "Dev Direct Shared Library (.so)"
            info["is_dev"] = True
        else:
            info["mode"] = "Extension Wheel / Isolated Env"
            info["is_dev"] = False
    except ImportError as e:
        info["error"] = str(e)

    return info
