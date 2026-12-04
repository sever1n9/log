"""Der "Oppenheimer"-Look: Tonkurve, Sättigung, Hauttöne, Split-Toning.

Reihenfolge der Verarbeitung (jede Stufe ist ein Parameter in config/looks.toml):

  S-Log3-Signal
   1. decode S-Log3 -> Szenen-linear (S-Gamut3.Cine)          colorscience.py
   2. Matrix S-Gamut3.Cine -> Rec.709 (+ weiche Gamut-Kompr.) colorscience.py
   3. Belichtung  (exposure_ev + Korrektur für Grauwert-Lage)  linear, in Blenden
   4. Farbtemperatur (temperature)                             linear, R/B-Gain
   5. Filmische Tonkurve pro Kanal  -> Display-linear          tonescale()
   6. Gamma 2.4 kodieren
   7. Sättigung, Hauttöne, Split-Toning (in Y'CbCr)            apply_color()
   8. Schwarzpunkt                                              black_point
  Rec.709-Signal

Warum die Tonkurve so aussieht
------------------------------
tonescale() ist eine Michaelis-Menten/Naka-Rushton-Kurve mit Toe
(bekannt aus D. Siragusanos Arbeiten / OpenDRT):

    f(x)  = peak * ( x / (x + s) ) ^ contrast       Schulter: rollt weich gegen `peak`
    y     = f^2 / (f + toe)                          Toe: drückt die Schatten

  * contrast  (Exponent p): Steilheit in den Mitten. 1.0 = flach, 1.2 ≈
    "normales" Video, 1.35-1.5 = harter Print-Film-Kontrast.
  * toe:      wie stark die tiefen Schatten nach unten gezogen werden. 0.01 ist
    neutral, 0.02-0.04 ergibt die "schweren" Oppenheimer-Schatten.
  * mid_gray_out: wo 18 %-Grau im fertigen Rec.709-Bild landet (Signalwert).
    Neutral wären ~0.42-0.45; 0.36-0.40 ergibt das gedrückte, düstere Bild.
  * peak: Asymptote der Schulter. Leicht > 1.0, damit Spitzlichter erst bei
    ca. +5 Blenden wirklich weiß werden – sie rollen weich ab statt zu clippen.
  `s` wird automatisch so gelöst, dass mid_gray_out exakt getroffen wird –
  Kontrast und Helligkeit sind also unabhängig einstellbar.

Die Kurve wird PRO KANAL angewendet (wie die drei Farbschichten eines Films).
Dadurch entsättigen helle Bereiche von selbst Richtung Weiß und tiefe Schatten
werden dichter – genau das typische Kodak-Verhalten.
"""
from __future__ import annotations

from dataclasses import dataclass, fields

import numpy as np

from . import colorscience as cs


@dataclass
class LookParams:
    # --- Eingang ------------------------------------------------------------
    input_levels: str = "legal"        # "legal" (ZV-E1/ffmpeg) oder "full"
    slog3_gray_percent: float = 41.0   # wo die Graukarte im Footage liegt (S-Log3-Soll: 41 %)
    # --- Belichtung & Tonkurve ---------------------------------------------
    exposure_ev: float = -0.35         # Look-Offset in Blenden (negativ = düsterer)
    contrast: float = 1.38             # Exponent der S-Kurve
    toe: float = 0.022                 # Schatten-Gewicht
    mid_gray_out: float = 0.385        # Zielsignal für 18 %-Grau
    peak: float = 1.03                 # Schulter-Asymptote
    black_point: float = 0.012         # >0 senkt den Schwarzpunkt ab (Crush), <0 hebt an (Fade)
    # --- Farbe ---------------------------------------------------------------
    temperature: float = 0.03          # >0 wärmer, <0 kühler (Blenden-Gain R vs. B)
    saturation: float = 0.75           # global, 1.0 = unverändert
    highlight_desat: float = 0.25      # zusätzliche Entsättigung in den Lichtern (0..1)
    skin_hue: float = 22.0             # Mitte des Hautton-Bereichs (HSV-Grad, 0=rot, 60=gelb)
    skin_width: float = 24.0           # Breite des Hautton-Bereichs (Grad)
    skin_hue_shift: float = 6.0        # Drehung Richtung Amber (Grad, + = gelber/wärmer)
    skin_saturation: float = 1.12      # Hauttöne relativ zur globalen Sättigung
    # --- Split-Toning (Hue in HSV-Grad: 0 rot, 40 amber, 180 cyan, 195 teal, 240 blau)
    shadow_hue: float = 192.0
    shadow_amount: float = 0.035
    highlight_hue: float = 38.0
    highlight_amount: float = 0.028
    split_balance: float = 0.42        # Luma-Trennpunkt zwischen Schatten und Lichtern

    @classmethod
    def from_dict(cls, d: dict) -> "LookParams":
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in names})


# ------------------------------------------------------------------ Tonkurve
def _ts_raw(x, contrast, toe, peak, s):
    x = np.maximum(x, 0.0)
    f = peak * np.power(x / (x + s), contrast)
    return f * f / (f + toe)


def solve_scale(contrast: float, toe: float, peak: float, gray_display: float) -> float:
    """Findet s so, dass tonescale(0.18) == gray_display (Bisektion in log s)."""
    lo, hi = 1e-4, 1e4                       # großes s -> dunkler
    for _ in range(200):
        mid = np.sqrt(lo * hi)
        if _ts_raw(0.18, contrast, toe, peak, mid) > gray_display:
            lo = mid
        else:
            hi = mid
    return float(np.sqrt(lo * hi))


def tonescale(x: np.ndarray, p: LookParams) -> np.ndarray:
    """Szenen-linear -> Display-linear."""
    gray_display = cs.display_decode_g24(p.mid_gray_out)
    s = solve_scale(p.contrast, p.toe, p.peak, gray_display)
    return _ts_raw(x, p.contrast, p.toe, p.peak, s)


# ------------------------------------------------------------------ Farbe
def _smoothstep(e0, e1, x):
    t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _hue_direction(hue_deg: float) -> np.ndarray:
    """Chroma-Richtung eines HSV-Farbtons als lumaneutraler RGB-Offset (Länge 1)."""
    h = (hue_deg % 360.0) / 60.0
    c = np.clip(np.array([abs(h - 3) - 1, 2 - abs(h - 2), 2 - abs(h - 4)]), 0, 1)
    d = c - np.dot(cs.LUMA_709, c)
    return d / np.linalg.norm(d)


def _hsv_hue(rgb: np.ndarray) -> np.ndarray:
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    mx, mn = rgb.max(-1), rgb.min(-1)
    d = np.where(mx - mn < 1e-9, 1e-9, mx - mn)
    h = np.where(mx == r, ((g - b) / d) % 6, np.where(mx == g, (b - r) / d + 2, (r - g) / d + 4))
    return h * 60.0


def apply_color(v: np.ndarray, p: LookParams) -> np.ndarray:
    """Farbarbeit auf dem Gamma-2.4-Signal (wahrnehmungsnah, wie in Resolve)."""
    y = v @ cs.LUMA_709
    chroma = v - y[..., None]                      # lumaneutraler Farbanteil

    # Hautton-Maske: Gauß um skin_hue, nur wo überhaupt Farbe ist
    hue = _hsv_hue(v)
    dist = (hue - p.skin_hue + 180.0) % 360.0 - 180.0
    sat_hsv = (v.max(-1) - v.min(-1)) / np.maximum(v.max(-1), 1e-6)
    skin = np.exp(-0.5 * (dist / (p.skin_width * 0.5)) ** 2) * _smoothstep(0.05, 0.2, sat_hsv) \
        * _smoothstep(0.05, 0.25, y) * (1 - _smoothstep(0.6, 0.9, sat_hsv))

    # Hauttöne Richtung Amber drehen (Rotation in der Cb/Cr-Ebene)
    kb, kr = 1.8556, 1.5748
    cb, cr = chroma[..., 2] / kb, chroma[..., 0] / kr
    ang = np.deg2rad(p.skin_hue_shift) * skin
    cb, cr = cb * np.cos(ang) - cr * np.sin(ang), cb * np.sin(ang) + cr * np.cos(ang)

    # Sättigung: global * Hautton-Ausnahme * Entsättigung in den Lichtern
    sat = p.saturation * (1.0 + (p.skin_saturation - 1.0) * skin)
    sat = sat * (1.0 - p.highlight_desat * _smoothstep(0.55, 1.0, y))
    cb, cr = cb * sat, cr * sat

    # zurück nach RGB (Y' bleibt erhalten)
    r = y + kr * cr
    b = y + kb * cb
    g = (y - cs.LUMA_709[0] * r - cs.LUMA_709[2] * b) / cs.LUMA_709[1]
    out = np.stack([r, g, b], axis=-1)

    # Split-Toning: Schatten teal, Lichter warm – lumaneutral addiert
    w_sh = 1.0 - _smoothstep(0.0, p.split_balance, y)
    w_sh = w_sh * _smoothstep(0.0, 0.06, y)       # tiefstes Schwarz bleibt neutral
    w_hi = _smoothstep(p.split_balance, 1.0, y)
    out = out + (p.shadow_amount * w_sh)[..., None] * _hue_direction(p.shadow_hue) \
              + (p.highlight_amount * w_hi)[..., None] * _hue_direction(p.highlight_hue)
    return out


# ------------------------------------------------------------------ Gesamtpipeline
def exposure_compensation_ev(p: LookParams) -> float:
    """Wenn das Footage heller/dunkler belichtet ist als S-Log3-Soll (41 %)."""
    gray_lin = cs.slog3_cv_to_linear(p.slog3_gray_percent / 100.0 * 1023.0)
    return float(np.log2(0.18 / max(gray_lin, 1e-6)))


def look_from_scene_linear_709(lin: np.ndarray, p: LookParams) -> np.ndarray:
    """Szenen-linear Rec.709 -> fertiges Rec.709 Gamma-2.4-Signal mit Look."""
    gain = 2.0 ** (p.exposure_ev + exposure_compensation_ev(p))
    lin = lin * gain
    wb = np.array([2.0 ** p.temperature, 1.0, 2.0 ** -p.temperature])
    wb = wb / np.dot(cs.LUMA_709, wb)              # Helligkeit konstant halten
    lin = lin * wb
    disp = tonescale(lin, p)
    v = cs.display_encode_g24(disp)
    v = apply_color(v, p)
    v = (v - p.black_point) / (1.0 - p.black_point)
    return np.clip(v, 0.0, 1.0)


def slog3_to_look(signal: np.ndarray, p: LookParams) -> np.ndarray:
    """Komplette Transformation: S-Gamut3.Cine/S-Log3-Signal -> Rec.709 mit Look."""
    lin_sg3c = cs.slog3_to_linear(signal, p.input_levels)
    lin_709 = cs.apply_matrix(lin_sg3c, cs.SGAMUT3CINE_TO_REC709)
    lin_709 = cs.gamut_compress(lin_709)
    return look_from_scene_linear_709(lin_709, p)


# Für Resolve-Variante A (CST -> ... -> Look-LUT): Das Eingangsbild ist schon
# Rec.709 Gamma 2.4 aus der CST (Tone Mapping "DaVinci"). Wir rechnen es mit
# einer neutralen Reinhard-artigen Kurve (Grau 18 % bleibt 18 %) zurück in
# Szenen-linear und wenden dann denselben Look an.
NEUTRAL_S = 0.82   # x/(x+s) mit f(0.18)=0.18 -> s=0.82


def rec709_to_look(signal: np.ndarray, p: LookParams) -> np.ndarray:
    y = np.clip(cs.display_decode_g24(signal), 0.0, 0.995)
    lin = NEUTRAL_S * y / (1.0 - y)
    return look_from_scene_linear_709(lin, p)
