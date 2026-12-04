"""Lädt config/looks.toml und liefert Look- und Effekt-Parameter je Preset."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, fields
from pathlib import Path

from .look import LookParams

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "looks.toml"
LUT_DIR = ROOT / "luts"
PRESETS = ("light", "medium", "dark")


@dataclass
class EffectParams:
    grain_strength: float = 7
    grain_size: float = 1.6
    halation_strength: float = 0.18
    halation_threshold: float = 0.72
    halation_radius: float = 0.006
    vignette_strength: float = 0.35

    @classmethod
    def from_dict(cls, d: dict) -> "EffectParams":
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in names})


def load_raw(path: Path = CONFIG_PATH) -> dict:
    with open(path, "rb") as fh:
        return tomllib.load(fh)


def preset_dict(name: str, path: Path = CONFIG_PATH) -> dict:
    raw = load_raw(path)
    presets = raw.get("presets", {})
    if name not in presets:
        raise KeyError(f"Preset {name!r} unbekannt. Verfügbar: {', '.join(presets)}")
    merged = dict(raw.get("base", {}))
    merged.update(presets[name])
    return merged


def look_params(name: str, path: Path = CONFIG_PATH) -> LookParams:
    return LookParams.from_dict(preset_dict(name, path))


def effect_params(name: str, path: Path = CONFIG_PATH) -> EffectParams:
    return EffectParams.from_dict(preset_dict(name, path))
