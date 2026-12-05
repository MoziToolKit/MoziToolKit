"""
MoziToolKit Yefira Selection Ingestion Helper.

Thin Data-In / Data-Out facade backed by Rust `mtk-save` (`libmtk_py`).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Tuple

from ...bridge.engine import require_libmtk

YEFIRA_SELECTION_FILENAME = "yefira_selection.json"


@dataclass(frozen=True)
class YefiraSelection:
    """Canonical 3D selection imported from Yefira mod storage."""

    pos1: Tuple[int, int, int]
    pos2: Tuple[int, int, int]
    min_coord: Tuple[int, int, int]
    max_coord: Tuple[int, int, int]
    dimension: str
    raw_dimension: str
    size: Tuple[int, int, int]
    volume: int


def normalize_dimension(raw_dim: Optional[str]) -> str:
    """Normalizes a Minecraft dimension identifier via Rust `mtk-save`."""
    mtk = require_libmtk("normalize_dimension")
    if raw_dim is not None and not isinstance(raw_dim, str):
        raw_dim = None
    return mtk.normalize_dimension(raw_dim)


def resolve_world_directory(path: str | Path | None) -> Optional[Path]:
    """Resolves the root directory of a Minecraft save via Rust `mtk-save`."""
    if not path:
        return None
    mtk = require_libmtk("resolve_world_directory")
    resolved = mtk.resolve_world_directory(str(path))
    return Path(resolved) if resolved else None


def load_yefira_selection(path: str | Path | None) -> Optional[YefiraSelection]:
    """Loads and normalizes Yefira selection data via Rust `mtk-save`."""
    if not path:
        return None
    mtk = require_libmtk("load_yefira_selection")
    raw = mtk.load_yefira_selection(str(path))
    if not raw:
        return None
    return YefiraSelection(
        pos1=tuple(raw["pos1"]),
        pos2=tuple(raw["pos2"]),
        min_coord=tuple(raw["min_coord"]),
        max_coord=tuple(raw["max_coord"]),
        dimension=str(raw["dimension"]),
        raw_dimension=str(raw["raw_dimension"]),
        size=tuple(raw["size"]),
        volume=int(raw["volume"]),
    )


__all__ = [
    "YEFIRA_SELECTION_FILENAME",
    "YefiraSelection",
    "normalize_dimension",
    "resolve_world_directory",
    "load_yefira_selection",
]
