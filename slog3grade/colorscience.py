"""Farbwissenschaft: Sony S-Log3, S-Gamut3.Cine, Rec.709.

Alles hier ist "neutral" (kein Look). Der Look selbst steckt in look.py.

S-Log3 (Sony Technical Summary "S-Gamut3.Cine/S-Log3", 2016)
-----------------------------------------------------------
Sony definiert die Kurve auf 10-Bit-Codewerten (CV, 0..1023):

    Schwarz (0 %)          ->  95 CV   (9,3 %)
    Mittelgrau (18 %)      -> 420 CV   (41,1 %)
    Weiß (90 %)            -> 598 CV   (58,4 %)

    linear = 10^((CV - 420) / 261.5) * (0.18 + 0.01) - 0.01      fuer CV >= 171.21
    linear = (CV - 95) * 0.01125 / (171.2102946929 - 95)          darunter (linearer Toe)

"linear" ist Szenen-Reflexion: 0.18 = Graukarte, 1.0 = 100 % Weiß.

Pegel (legal vs. full)
----------------------
Die ZV-E1 schreibt YCbCr im "Video/Legal"-Bereich (Y: 64..940). ffmpeg (und
Resolve bei "Auto/Video"-Pegeln) spreizt das beim Umwandeln nach RGB auf 0..1,
d.h. der LUT-Eingang x entspricht CV = 64 + x*876. Mit input_levels="legal"
rechnen wir genau so zurück. "full" nimmt x direkt als CV/1023. Der Unterschied
beträgt nur ~0,06 Blenden – praktisch unsichtbar, aber so ist es exakt.

Gamut-Matrix
------------
S-Gamut3.Cine-Primärvalenzen (CIE xy):  R(0.766, 0.275)  G(0.225, 0.800)
B(0.089, -0.087), Weißpunkt D65 – derselbe wie Rec.709. Deshalb ist KEINE
chromatische Adaption (Bradford o.ä.) nötig: Die Matrix ist einfach
    M = (RGB->XYZ von Rec.709)^-1  @  (RGB->XYZ von S-Gamut3.Cine)
und wird unten direkt aus den Primärvalenzen berechnet (statt magischer
Zahlen). Ergebnis (gerundet, entspricht Sonys/Resolves Matrix):
    [[ 1.6269, -0.5401, -0.0868],
     [-0.1785,  1.4179, -0.2394],
     [-0.0444, -0.1959,  1.2404]]
Weil S-Gamut3.Cine größer als Rec.709 ist, entstehen bei sehr satten Farben
negative Werte. Die fängt gamut_compress() weich ab (statt hart zu clippen,
was Farbsprünge/Banding in Neon- oder LED-Licht erzeugt).
"""
from __future__ import annotations

import numpy as np

# ---------------------------------------------------------------- S-Log3
SLOG3_CUT_CV = 171.2102946929  # Übergang Toe <-> Log-Teil (10-Bit CV)


def slog3_cv_to_linear(cv: np.ndarray) -> np.ndarray:
    """S-Log3-Codewert (0..1023, float) -> Szenen-linear (0.18 = Grau)."""
    cv = np.asarray(cv, dtype=np.float64)
    log_part = np.power(10.0, (cv - 420.0) / 261.5) * (0.18 + 0.01) - 0.01
    toe_part = (cv - 95.0) * 0.01125 / (SLOG3_CUT_CV - 95.0)
    return np.where(cv >= SLOG3_CUT_CV, log_part, toe_part)


def linear_to_slog3_cv(lin: np.ndarray) -> np.ndarray:
    """Szenen-linear -> S-Log3-Codewert (0..1023). Inverse von oben."""
    lin = np.asarray(lin, dtype=np.float64)
    log_part = 420.0 + np.log10(np.maximum(lin + 0.01, 1e-10) / 0.19) * 261.5
    toe_part = lin * (SLOG3_CUT_CV - 95.0) / 0.01125 + 95.0
    return np.where(lin >= 0.01125000, log_part, toe_part)


def signal_to_cv(x: np.ndarray, levels: str = "legal") -> np.ndarray:
    """Normalisierter RGB-Wert (0..1, wie ffmpeg/Resolve ihn liefern) -> 10-Bit CV."""
    if levels == "legal":
        return 64.0 + np.asarray(x, dtype=np.float64) * 876.0
    if levels == "full":
        return np.asarray(x, dtype=np.float64) * 1023.0
    raise ValueError(f"input_levels muss 'legal' oder 'full' sein, nicht {levels!r}")


def cv_to_signal(cv: np.ndarray, levels: str = "legal") -> np.ndarray:
    if levels == "legal":
        return (np.asarray(cv, dtype=np.float64) - 64.0) / 876.0
    return np.asarray(cv, dtype=np.float64) / 1023.0


def slog3_to_linear(x: np.ndarray, levels: str = "legal") -> np.ndarray:
    return slog3_cv_to_linear(signal_to_cv(x, levels))


def linear_to_slog3(lin: np.ndarray, levels: str = "legal") -> np.ndarray:
    return cv_to_signal(linear_to_slog3_cv(lin), levels)


# ---------------------------------------------------------------- Gamuts
D65 = (0.3127, 0.3290)
PRIMARIES = {
    "sgamut3cine": ((0.766, 0.275), (0.225, 0.800), (0.089, -0.087)),
    "rec709": ((0.640, 0.330), (0.300, 0.600), (0.150, 0.060)),
}


def rgb_to_xyz_matrix(primaries, white=D65) -> np.ndarray:
    """Klassische Herleitung der RGB->XYZ-Matrix aus xy-Primärvalenzen."""
    def xyz(xy):
        x, y = xy
        return np.array([x / y, 1.0, (1.0 - x - y) / y])

    P = np.stack([xyz(p) for p in primaries], axis=1)  # Spalten = R, G, B
    S = np.linalg.solve(P, xyz(white))                 # Skalierung, damit 1,1,1 = Weiß
    return P * S


def gamut_matrix(src: str, dst: str) -> np.ndarray:
    return np.linalg.inv(rgb_to_xyz_matrix(PRIMARIES[dst])) @ rgb_to_xyz_matrix(PRIMARIES[src])


SGAMUT3CINE_TO_REC709 = gamut_matrix("sgamut3cine", "rec709")
REC709_TO_SGAMUT3CINE = np.linalg.inv(SGAMUT3CINE_TO_REC709)

# Rec.709-Luma-Gewichte (Y aus linearem RGB bzw. Y' aus Gamma-RGB)
LUMA_709 = np.array([0.2126, 0.7152, 0.0722])


def apply_matrix(rgb: np.ndarray, m: np.ndarray) -> np.ndarray:
    return rgb @ m.T


def gamut_compress(rgb: np.ndarray, threshold: float = 0.80, limit: float = 1.20,
                   power: float = 1.2) -> np.ndarray:
    """Weiche Gamut-Kompression (Prinzip wie ACES 'Reference Gamut Compression').

    Pro Kanal wird der Abstand zum Achromaten (max(R,G,B)) gemessen:
        d = (max - c) / max      -> 0 = neutral, 1 = Rand des Gamuts, >1 = negativ
    Abstände über `threshold` werden sanft so komprimiert, dass `limit` genau
    auf 1.0 (Gamut-Rand) landet. Alles unter threshold bleibt unverändert, d.h.
    Hauttöne und normale Farben werden nicht angefasst.
    """
    ach = np.max(rgb, axis=-1, keepdims=True)
    safe = np.where(np.abs(ach) < 1e-10, 1e-10, np.abs(ach))
    d = (ach - rgb) / safe

    # Skalierung so wählen, dass compress(limit) == 1.0
    t = threshold
    s = (limit - t) / np.power(np.power((1.0 - t) / (limit - t), -power) - 1.0, 1.0 / power)
    over = np.maximum(d - t, 0.0) / s
    dc = np.where(d > t, t + s * over / np.power(1.0 + np.power(over, power), 1.0 / power), d)
    out = ach - dc * safe
    return np.where(ach > 0, out, rgb)


# ---------------------------------------------------------------- Rec.709 Display
def display_encode_g24(lin_display: np.ndarray) -> np.ndarray:
    """Display-linear -> Rec.709/BT.1886 Gamma 2.4 Signal (0..1)."""
    return np.power(np.clip(lin_display, 0.0, None), 1.0 / 2.4)


def display_decode_g24(signal: np.ndarray) -> np.ndarray:
    return np.power(np.clip(signal, 0.0, None), 2.4)
