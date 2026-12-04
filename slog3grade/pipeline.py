"""ffmpeg-Pipeline: LUT + optional Halation, Vignette, Filmkorn -> H.264/H.265 Rec.709.

Signalfluss (alles in 16-Bit-RGB, damit 10-Bit-S-Log3 nicht bandet):

  Y'CbCr (Video-Pegel, BT.709-Matrix)
    -> scale  : nach RGB 16 Bit (gbrp16le), Video-Pegel werden auf 0..1 gespreizt
    -> lut3d  : S-Log3/S-Gamut3.Cine -> Rec.709 + Look (tetraedrische Interpolation)
    -> Halation: Lichter isolieren, klein rechnen, weichzeichnen, rot-orange
                 einfärben, additiv zurückmischen (wie Licht, das im Film
                 an der Rückseite reflektiert wird)
    -> Vignette: 16-Bit-Maske aus numpy, "multiply" (ffmpegs vignette-Filter
                 arbeitet nur in 8 Bit -> Banding, daher eigene Maske)
    -> Korn   : graues Rauschbild in 1/grain_size Auflösung erzeugen, hoch-
                 skalieren (-> runderes, filmischeres Korn), "grainmerge"
    -> scale  : zurück nach Y'CbCr BT.709, Video-Pegel, als Rec.709 getaggt
    -> Encoder: NVENC / VideoToolbox wenn verfügbar, sonst libx264/libx265
"""
from __future__ import annotations

import json
import math
import os
import platform
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Callable

import numpy as np

from . import config, lut

FFMPEG = os.environ.get("FFMPEG", "ffmpeg")
FFPROBE = os.environ.get("FFPROBE", "ffprobe")
PREVIEW_HEIGHT = 540


class GradeError(RuntimeError):
    pass


# ------------------------------------------------------------------ Probe
@dataclass
class MediaInfo:
    width: int
    height: int
    fps: float
    duration: float
    has_audio: bool
    color_space: str
    color_range: str
    pix_fmt: str


def probe(path: Path) -> MediaInfo:
    cmd = [FFPROBE, "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)]
    try:
        data = json.loads(subprocess.run(cmd, capture_output=True, check=True, text=True).stdout)
    except subprocess.CalledProcessError as e:
        raise GradeError(f"ffprobe konnte die Datei nicht lesen: {e.stderr.strip()[-300:]}") from e
    vids = [s for s in data.get("streams", []) if s.get("codec_type") == "video"
            and not s.get("disposition", {}).get("attached_pic")]
    if not vids:
        raise GradeError("Keine Videospur gefunden.")
    v = vids[0]
    w, h = int(v["width"]), int(v["height"])
    rot = 0
    for sd in v.get("side_data_list", []):
        if "rotation" in sd:
            rot = int(sd["rotation"])
    if abs(rot) % 180 == 90:
        w, h = h, w
    num, den = (v.get("avg_frame_rate") or v.get("r_frame_rate") or "25/1").split("/")
    fps = float(num) / float(den) if float(den) else 25.0
    dur = float(v.get("duration") or data.get("format", {}).get("duration") or 0)
    return MediaInfo(
        width=w, height=h, fps=fps or 25.0, duration=dur,
        has_audio=any(s.get("codec_type") == "audio" for s in data["streams"]),
        color_space=v.get("color_space", "unknown"),
        color_range=v.get("color_range", "unknown"),
        pix_fmt=v.get("pix_fmt", "unknown"),
    )


# ------------------------------------------------------------------ Hardware
def _encoder_works(name: str, extra: list[str]) -> bool:
    cmd = [FFMPEG, "-hide_banner", "-v", "error", "-f", "lavfi", "-i",
           "color=c=gray:s=256x256:r=25:d=0.2", *extra, "-c:v", name, "-f", "null", "-"]
    try:
        return subprocess.run(cmd, capture_output=True, timeout=20).returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        return False


@lru_cache(maxsize=None)
def detect_hw() -> str:
    """'videotoolbox' (Mac), 'nvenc' (Nvidia) oder 'software'.

    Es reicht nicht, dass ffmpeg den Encoder kennt (viele Builds enthalten NVENC
    auch ohne GPU) – wir machen einen echten Mini-Encode als Test.
    """
    if platform.system() == "Darwin" and _encoder_works("h264_videotoolbox", ["-pix_fmt", "yuv420p"]):
        return "videotoolbox"
    if _encoder_works("h264_nvenc", ["-pix_fmt", "yuv420p"]):
        return "nvenc"
    return "software"


def _bitrate(w: int, h: int, fps: float, proxy: bool) -> str:
    # ~0.12 bit/Pixel für Master-Qualität (4K30 ≈ 30 Mbit/s, 4K60 ≈ 60 Mbit/s)
    bpp = 0.05 if proxy else 0.12
    return f"{max(1, round(w * h * fps * bpp / 1e6))}M"


def encoder_args(codec: str, hw: str, w: int, h: int, fps: float, proxy: bool = False,
                 grain: bool = False) -> list[str]:
    # x264/x265 glätten feines Korn sonst weg -> "-tune grain" (größere Dateien)
    tune = ["-tune", "grain"] if grain and not proxy else []
    tag = ["-tag:v", "hvc1"] if codec == "h265" else []   # hvc1 -> spielt auf iPhone/Mac
    if hw == "nvenc":
        if codec == "h265":
            return ["-c:v", "hevc_nvenc", "-preset", "p4" if proxy else "p6", "-rc", "vbr",
                    "-cq", "28" if proxy else "20", "-b:v", "0", "-profile:v", "main10",
                    "-pix_fmt", "p010le", *tag]
        return ["-c:v", "h264_nvenc", "-preset", "p4" if proxy else "p6", "-rc", "vbr",
                "-cq", "28" if proxy else "19", "-b:v", "0", "-profile:v", "high", "-pix_fmt", "yuv420p"]
    if hw == "videotoolbox":
        br = _bitrate(w, h, fps, proxy)
        if codec == "h265":
            return ["-c:v", "hevc_videotoolbox", "-b:v", br, "-profile:v", "main10",
                    "-pix_fmt", "p010le", *tag]
        return ["-c:v", "h264_videotoolbox", "-b:v", br, "-profile:v", "high", "-pix_fmt", "yuv420p"]
    if codec == "h265":
        return ["-c:v", "libx265", "-preset", "veryfast" if proxy else "medium",
                "-crf", "28" if proxy else "18", "-pix_fmt", "yuv420p10le",
                "-x265-params", "log-level=error", *tune, *tag]
    return ["-c:v", "libx264", "-preset", "veryfast" if proxy else "medium",
            "-crf", "26" if proxy else "17", "-profile:v", "high", "-pix_fmt", "yuv420p", *tune]


def hwaccel_decode_args(hw: str) -> list[str]:
    # Dekodieren auf der GPU, Frames dann in den RAM (die Filter laufen auf der CPU).
    # ZV-E1 4:2:2 10 Bit kann nicht jede GPU dekodieren -> bei Fehler Software-Retry.
    return {"videotoolbox": ["-hwaccel", "videotoolbox"], "nvenc": ["-hwaccel", "cuda"]}.get(hw, [])


# ------------------------------------------------------------------ Vignette-Maske
def vignette_mask(w: int, h: int, strength: float, out_dir: Path) -> Path:
    """16-Bit-PGM: 1.0 in der Mitte, sanft (cos^4-artig, elliptisch) zu den Ecken."""
    path = out_dir / f"vignette_{w}x{h}_{strength:.3f}.pgm"
    if path.exists():
        return path
    ys, xs = np.mgrid[0:h, 0:w].astype(np.float32)
    nx, ny = (xs - (w - 1) / 2) / (w / 2), (ys - (h - 1) / 2) / (h / 2)
    r = np.sqrt(nx * nx + ny * ny) / math.sqrt(2.0)        # 0 Mitte, 1 Ecke
    corner = 1.0 - 0.55 * float(np.clip(strength, 0, 1))  # Helligkeit in der Ecke
    t = np.clip((r - 0.25) / 0.75, 0, 1)
    t = t * t * (3 - 2 * t)                                # smoothstep
    mask = 1.0 - (1.0 - corner) * t
    data = np.round(mask * 65535).astype(">u2")
    with open(path, "wb") as fh:
        fh.write(f"P5\n{w} {h}\n65535\n".encode())
        fh.write(data.tobytes())
    return path


# ------------------------------------------------------------------ Graph
@dataclass
class GradeOptions:
    preset: str = "medium"
    grain: bool = False
    halation: bool = True
    vignette: bool = True
    codec: str = "h264"                    # h264 | h265
    hw: str = "auto"                       # auto | software | nvenc | videotoolbox
    proxy: bool = False                    # nur kleine Vorschau (schnell)
    preview_path: Path | None = None       # zusätzlich eine kleine Vorschau im selben Lauf
    max_height: int | None = None          # optional herunterskalieren


@dataclass
class GradeResult:
    output: Path
    preview: Path | None
    encoder: str
    seconds: float
    command: list[str] = field(default_factory=list)


def _esc(path: Path) -> str:
    """Pfad für ffmpeg-Filtergraph escapen (Doppelpunkt, Backslash, Quote)."""
    s = str(path).replace("\\", "/")
    return "'" + s.replace("'", r"'\''").replace(":", r"\:") + "'"


def build_command(src: Path, dst: Path, opts: GradeOptions, info: MediaInfo, hw: str,
                  work_dir: Path) -> list[str]:
    fx = config.effect_params(opts.preset)
    lut_path = lut.full_lut_path(opts.preset)
    w, h = info.width, info.height
    if opts.proxy:
        h_target = min(PREVIEW_HEIGHT, h)
    else:
        h_target = min(opts.max_height or h, h)
    w_target = int(round(w * h_target / h / 2) * 2)
    h_target = int(h_target // 2 * 2)
    scaled = (w_target, h_target) != (w, h)
    fw, fh = (w_target, h_target)

    in_matrix = "bt2020" if info.color_space.startswith("bt2020") else "bt709"
    in_range = "pc" if info.color_range in ("pc", "jpeg") else "tv"

    inputs: list[str] = [*hwaccel_decode_args(hw), "-i", str(src)]
    chains: list[str] = []
    n_in = 1
    size = f":w={fw}:h={fh}" if scaled else ""
    chains.append(f"[0:v]scale=in_color_matrix={in_matrix}:in_range={in_range}{size}"
                  f":flags=bicubic+accurate_rnd+full_chroma_int,format=gbrp16le,"
                  f"lut3d=file={_esc(lut_path)}:interp=tetrahedral[graded]")
    cur = "graded"

    if opts.halation and fx.halation_strength > 0:
        sw, sh = max(2, fw // 4 // 2 * 2), max(2, fh // 4 // 2 * 2)
        sigma = max(0.5, fx.halation_radius * sw * 2.0)
        thr = float(np.clip(fx.halation_threshold, 0, 0.99))
        chains.append(
            f"[{cur}]split[hbase][hsrc];"
            f"[hsrc]scale={sw}:{sh}:flags=area,"
            f"colorlevels=rimin={thr}:gimin={thr}:bimin={thr},"
            f"gblur=sigma={sigma:.2f}:steps=3,"
            f"colorchannelmixer=rr=1:rg=0:rb=0:gr=0.25:gg=0.25:gb=0:br=0:bg=0:bb=0.08,"
            f"scale={fw}:{fh}:flags=bicubic[hglow];"
            f"[hbase][hglow]blend=all_mode=addition:all_opacity={fx.halation_strength:.3f}[hal]")
        # Hinweis: NICHT "screen" verwenden – ffmpeg 6.x rechnet screen in 16 Bit
        # falsch (hebt R/G an). "addition" ist korrekt und für Licht ohnehin passender.
        cur = "hal"

    if opts.vignette and fx.vignette_strength > 0:
        mask = vignette_mask(fw, fh, fx.vignette_strength, work_dir)
        inputs += ["-loop", "1", "-framerate", f"{info.fps:.6f}", "-i", str(mask)]
        chains.append(f"[{n_in}:v]format=gbrp16le[vmask];"
                      f"[{cur}][vmask]blend=all_mode=multiply:shortest=1[vig]")
        n_in += 1
        cur = "vig"

    if opts.grain and fx.grain_strength > 0:
        gs = max(1.0, fx.grain_size)
        gw, gh = max(2, int(fw / gs) // 2 * 2), max(2, int(fh / gs) // 2 * 2)
        chains.append(
            # 0x828282 statt 0x808080: ffmpegs noise-Filter hat einen Bias von ca.
            # -0.008 – so bleibt die mittlere Helligkeit beim Korn unverändert.
            f"color=c=0x828282:s={gw}x{gh}:r={info.fps:.6f},format=gray16le,"
            f"noise=c0s={fx.grain_strength:.1f}:c0f=t,"
            f"scale={fw}:{fh}:flags=bicubic,format=gbrp16le[grain];"
            f"[{cur}][grain]blend=all_mode=grainmerge:shortest=1[grn]")
        cur = "grn"

    out_fmt = "yuv420p10le" if opts.codec == "h265" else "yuv420p"
    to_yuv = f"scale=out_color_matrix=bt709:out_range=tv:flags=bicubic+accurate_rnd,format={out_fmt}"
    tags = ["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
            "-color_range", "tv"]

    outputs: list[str] = []
    if opts.preview_path and not opts.proxy:
        pw = int(round(fw * min(PREVIEW_HEIGHT, fh) / fh / 2) * 2)
        ph = min(PREVIEW_HEIGHT, fh) // 2 * 2
        chains.append(f"[{cur}]split[mainout][prevsrc];"
                      f"[mainout]{to_yuv}[vout];"
                      f"[prevsrc]scale={pw}:{ph}:flags=area,"
                      f"scale=out_color_matrix=bt709:out_range=tv,format=yuv420p[pout]")
    else:
        chains.append(f"[{cur}]{to_yuv}[vout]")

    audio = ["-map", "0:a:0?", "-c:a", "aac", "-b:a", "128k" if opts.proxy else "256k"] \
        if info.has_audio else ["-an"]
    outputs += ["-map", "[vout]", *audio,
                *encoder_args(opts.codec, hw, fw, fh, info.fps, proxy=opts.proxy,
                                 grain=opts.grain and fx.grain_strength > 0),
                *tags, "-movflags", "+faststart", str(dst)]
    if opts.preview_path and not opts.proxy:
        p_audio = ["-map", "0:a:0?", "-c:a", "aac", "-b:a", "96k"] if info.has_audio else ["-an"]
        outputs += ["-map", "[pout]", *p_audio,
                    *encoder_args("h264", hw, pw, ph, info.fps, proxy=True),
                    *tags, "-movflags", "+faststart", str(opts.preview_path)]

    return [FFMPEG, "-hide_banner", "-nostdin", "-y", "-v", "error", "-nostats",
            "-progress", "pipe:1", *inputs,
            "-filter_complex", ";".join(chains), *outputs]


# ------------------------------------------------------------------ Ausführen
def _run(cmd: list[str], duration: float, progress: Callable[[float], None] | None,
         cancel: Callable[[], bool] | None) -> None:
    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err, text=True, bufsize=1)
        assert proc.stdout is not None
        for line in proc.stdout:
            if cancel and cancel():
                proc.kill()
                proc.wait()
                raise GradeError("Abgebrochen.")
            m = re.match(r"out_time_us=(\d+)", line)
            if m and progress and duration > 0:
                progress(min(0.999, int(m.group(1)) / 1e6 / duration))
        code = proc.wait()
        if code != 0:
            err.seek(0)
            tail = err.read().decode(errors="replace").strip()[-1500:]
            raise GradeError(f"ffmpeg Fehler (Exit {code}):\n{tail}")
    if progress:
        progress(1.0)


def grade(src: Path | str, dst: Path | str, opts: GradeOptions | None = None,
          progress: Callable[[float], None] | None = None,
          cancel: Callable[[], bool] | None = None) -> GradeResult:
    import time

    opts = opts or GradeOptions()
    src, dst = Path(src), Path(dst)
    if opts.preset not in config.PRESETS:
        raise GradeError(f"Unbekanntes Preset {opts.preset!r}")
    if opts.codec not in ("h264", "h265"):
        raise GradeError("codec muss h264 oder h265 sein")
    lut.ensure_luts()
    info = probe(src)
    hw = detect_hw() if opts.hw == "auto" else opts.hw
    work_dir = Path(tempfile.gettempdir()) / "slog3grade"
    work_dir.mkdir(exist_ok=True)
    dst.parent.mkdir(parents=True, exist_ok=True)

    t0 = time.time()
    cmd = build_command(src, dst, opts, info, hw, work_dir)
    try:
        _run(cmd, info.duration, progress, cancel)
    except GradeError as e:
        if hw == "software" or "Abgebrochen" in str(e):
            raise
        # GPU kann z.B. 4:2:2-10-Bit nicht dekodieren -> komplett in Software wiederholen
        hw = "software"
        cmd = build_command(src, dst, opts, info, hw, work_dir)
        _run(cmd, info.duration, progress, cancel)
    return GradeResult(dst, opts.preview_path if not opts.proxy else None, hw, time.time() - t0, cmd)


def ffmpeg_available() -> bool:
    return shutil.which(FFMPEG) is not None and shutil.which(FFPROBE) is not None
