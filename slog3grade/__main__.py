"""Kommandozeile.

    python -m slog3grade serve [--port 8000]           Web-App starten
    python -m slog3grade lut [--size 65]               alle LUTs erzeugen
    python -m slog3grade grade IN [OUT] [optionen]     einen Clip graden
    python -m slog3grade info                          Hardware / Matrix anzeigen
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import config


def _progress(frac: float) -> None:
    bar = int(frac * 30)
    sys.stdout.write(f"\r  [{'#' * bar}{'.' * (30 - bar)}] {frac * 100:5.1f} %")
    sys.stdout.flush()


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="slog3grade", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="Web-App starten")
    s.add_argument("--host", default="0.0.0.0")
    s.add_argument("--port", type=int, default=8000)

    l = sub.add_parser("lut", help=".cube-LUTs erzeugen")
    l.add_argument("--size", type=int, default=65)
    l.add_argument("--preset", choices=config.PRESETS)

    g = sub.add_parser("grade", help="Clip per ffmpeg graden")
    g.add_argument("input", type=Path)
    g.add_argument("output", type=Path, nargs="?")
    g.add_argument("--preset", choices=config.PRESETS, default="medium")
    g.add_argument("--grain", action="store_true", help="Filmkorn an")
    g.add_argument("--no-halation", action="store_true")
    g.add_argument("--no-vignette", action="store_true")
    g.add_argument("--codec", choices=("h264", "h265"), default="h264")
    g.add_argument("--hw", choices=("auto", "software", "nvenc", "videotoolbox"), default="auto")
    g.add_argument("--proxy", action="store_true", help="nur schnelle 540p-Vorschau")
    g.add_argument("--max-height", type=int, help="z.B. 2160 oder 1080")

    sub.add_parser("info", help="erkannte Hardware und Farbmatrix anzeigen")
    a = ap.parse_args(argv)

    if a.cmd == "serve":
        from .webapp import serve
        serve(a.host, a.port)
    elif a.cmd == "lut":
        from . import lut
        names = [a.preset] if a.preset else list(config.PRESETS)
        for n in names:
            for p in lut.generate(n, a.size):
                print(f"  {p.relative_to(config.ROOT)}")
    elif a.cmd == "grade":
        from .pipeline import GradeOptions, grade
        out = a.output or a.input.with_name(
            f"{a.input.stem}_{a.preset}{'_proxy' if a.proxy else ''}.mp4")
        opts = GradeOptions(preset=a.preset, grain=a.grain, halation=not a.no_halation,
                            vignette=not a.no_vignette, codec=a.codec, hw=a.hw,
                            proxy=a.proxy, max_height=a.max_height)
        print(f"{a.input.name} -> {out.name}  (Preset {a.preset})")
        res = grade(a.input, out, opts, progress=_progress)
        print(f"\n  fertig in {res.seconds:.1f} s, Encoder: {res.encoder}")
    elif a.cmd == "info":
        import numpy as np
        from . import colorscience as cs
        from .pipeline import detect_hw
        np.set_printoptions(precision=7, suppress=True)
        print("S-Gamut3.Cine -> Rec.709 (aus Primärvalenzen):\n", cs.SGAMUT3CINE_TO_REC709)
        print("Hardware-Encoder:", detect_hw())


if __name__ == "__main__":
    main()
