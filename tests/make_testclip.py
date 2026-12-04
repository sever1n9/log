"""Erzeugt einen synthetischen S-Log3/S-Gamut3.Cine-Testclip wie von der ZV-E1.

10 Bit 4:2:2 H.264, Video-Pegel, BT.709-Matrix. Inhalt (Szenen-linear):
Graustufen -6..+6 Blenden, Hauttöne (hell/mittel/dunkel), satte Farbfelder,
eine helle "Lampe" (+5,5 Blenden) die sich bewegt, ein Himmelsverlauf.

    python tests/make_testclip.py out.mp4 [--seconds 3] [--width 1920]
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from slog3grade import colorscience as cs  # noqa: E402

SKIN = [(0.62, 0.40, 0.30), (0.42, 0.25, 0.17), (0.20, 0.11, 0.07)]  # lin. Reflexion
PATCHES = [(0.55, 0.06, 0.05), (0.06, 0.35, 0.08), (0.05, 0.10, 0.50), (0.60, 0.45, 0.04),
           (0.04, 0.35, 0.40), (0.45, 0.06, 0.40), (0.70, 0.20, 0.02), (0.02, 0.08, 0.12)]


def scene(w: int, h: int, t: float) -> np.ndarray:
    ys, xs = np.mgrid[0:h, 0:w].astype(np.float32)
    u, v = xs / w, ys / h
    img = np.zeros((h, w, 3), np.float32)
    # Himmel (oben): blau -> warm am Horizont, hell
    sky = np.stack([0.9 + 0.8 * v, 1.1 + 0.4 * v, 1.6 - 0.3 * v], -1) * 0.9
    img[:] = sky
    # Boden / Raum (untere 2/3): dunkler Raum mit Verlauf
    room = v > 0.33
    img[room] = (0.03 + 0.05 * (1 - u[room]))[:, None] * np.array([1.0, 0.95, 0.9])
    # Graustufen -6..+6 Blenden
    n = 13
    for i in range(n):
        x0, x1 = int(w * (0.05 + i * 0.9 / n)), int(w * (0.05 + (i + 1) * 0.9 / n)) - 2
        img[int(h * .38):int(h * .50), x0:x1] = 0.18 * 2.0 ** (i - 6)
    # Hauttöne
    for i, c in enumerate(SKIN):
        x0 = int(w * (0.05 + i * 0.13))
        img[int(h * .56):int(h * .80), x0:x0 + int(w * .11)] = c
    # Farbfelder
    for i, c in enumerate(PATCHES):
        x0 = int(w * (0.46 + (i % 4) * 0.125)); y0 = int(h * (0.56 + (i // 4) * 0.13))
        img[y0:y0 + int(h * .11), x0:x0 + int(w * .11)] = c
    # Bewegte Lampe (sehr hell, mit weichem Licht-Hof)
    cx, cy = w * (0.2 + 0.6 * (0.5 + 0.5 * np.sin(t * 2.0))), h * 0.88
    d2 = ((xs - cx) ** 2 + (ys - cy) ** 2) / (h * 0.03) ** 2
    img += (8.0 * np.exp(-d2 * 4) + 0.4 * np.exp(-d2 / 6))[..., None] * np.array([1.0, 0.8, 0.55])
    return img


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("--seconds", type=float, default=3.0)
    ap.add_argument("--width", type=int, default=1920)
    ap.add_argument("--fps", type=int, default=25)
    a = ap.parse_args()
    w = a.width // 2 * 2
    h = int(w * 9 / 16) // 2 * 2
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb48le",
           "-s", f"{w}x{h}", "-r", str(a.fps), "-i", "-",
           "-f", "lavfi", "-i", f"sine=frequency=440:duration={a.seconds}",
           "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv422p10le",
           "-c:v", "libx264", "-profile:v", "high422", "-crf", "8", "-preset", "fast",
           "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
           "-color_range", "tv", "-c:a", "aac", "-shortest", str(a.out)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    for f in range(int(a.seconds * a.fps)):
        lin709 = scene(w, h, f / a.fps)
        sg3c = cs.apply_matrix(lin709, cs.REC709_TO_SGAMUT3CINE)
        sig = cs.linear_to_slog3(np.maximum(sg3c, -0.005), "legal")
        proc.stdin.write(np.round(np.clip(sig, 0, 1) * 65535).astype("<u2").tobytes())
    proc.stdin.close()
    sys.exit(proc.wait())


if __name__ == "__main__":
    main()
