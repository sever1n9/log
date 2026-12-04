"""Schreibt .cube-3D-LUTs (Standard: 65 Punkte, Resolve- und ffmpeg-kompatibel)."""
from __future__ import annotations

from pathlib import Path

import numpy as np

from . import config
from .look import LookParams, rec709_to_look, slog3_to_look


def lut_grid(size: int) -> np.ndarray:
    """Gitter in .cube-Reihenfolge: Rot läuft am schnellsten, dann Grün, dann Blau."""
    axis = np.linspace(0.0, 1.0, size)
    b, g, r = np.meshgrid(axis, axis, axis, indexing="ij")
    return np.stack([r, g, b], axis=-1).reshape(-1, 3)


def write_cube(path: Path, table: np.ndarray, size: int, title: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="\n") as fh:
        fh.write(f'TITLE "{title}"\n')
        fh.write("# Erzeugt von slog3grade – Parameter: config/looks.toml\n")
        fh.write(f"LUT_3D_SIZE {size}\nDOMAIN_MIN 0.0 0.0 0.0\nDOMAIN_MAX 1.0 1.0 1.0\n")
        np.savetxt(fh, np.clip(table, 0.0, 1.0), fmt="%.6f")


def full_lut_path(preset: str) -> Path:
    return config.LUT_DIR / f"Oppenheimer_{preset.capitalize()}_SLog3SGamut3Cine_to_Rec709.cube"


def look_lut_path(preset: str) -> Path:
    return config.LUT_DIR / f"Oppenheimer_{preset.capitalize()}_LookOnly_Rec709.cube"


def generate(preset: str, size: int = 65, params: LookParams | None = None) -> tuple[Path, Path]:
    p = params or config.look_params(preset)
    grid = lut_grid(size)
    full = full_lut_path(preset)
    look = look_lut_path(preset)
    write_cube(full, slog3_to_look(grid, p), size,
               f"Oppenheimer {preset} - S-Gamut3.Cine/S-Log3 to Rec.709 G2.4")
    write_cube(look, rec709_to_look(grid, p), size,
               f"Oppenheimer {preset} - Look only, Rec.709 G2.4 in/out")
    return full, look


def generate_all(size: int = 65) -> list[Path]:
    out: list[Path] = []
    for name in config.PRESETS:
        out.extend(generate(name, size))
    return out


def ensure_luts(size: int = 65) -> None:
    """Erzeugt die LUTs neu, wenn sie fehlen oder Config/Code neuer sind."""
    src_mtime = max(config.CONFIG_PATH.stat().st_mtime,
                    *(f.stat().st_mtime for f in Path(__file__).parent.glob("*.py")))
    for name in config.PRESETS:
        paths = (full_lut_path(name), look_lut_path(name))
        if not all(p.exists() and p.stat().st_mtime >= src_mtime for p in paths):
            generate(name, size)
