"""Selbsttest: python tests/test_all.py   (oder: pytest -q tests)

Prüft Farbmathematik, LUT-Datei, ffmpeg-Pipeline (alle Optionen) und die
Web-App Ende-zu-Ende (Chunk-Upload, Job, Vorschau mit Range, Download, Löschen).
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from slog3grade import colorscience as cs, config, look, lut, pipeline  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="slog3test_"))
CLIP = TMP / "C0001_slog3.mp4"


def _clip() -> Path:
    if not CLIP.exists():
        subprocess.run([sys.executable, str(ROOT / "tests" / "make_testclip.py"), str(CLIP),
                        "--seconds", "2", "--width", "1280"], check=True)
    return CLIP


def _frame(path: Path, n: int = 10) -> np.ndarray:
    info = pipeline.probe(path)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vf",
                          f"select=eq(n\\,{n}),scale=in_color_matrix=bt709:in_range=tv:"
                          "flags=accurate_rnd+full_chroma_int,format=rgb48le",
                          "-frames:v", "1", "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, "<u2").reshape(info.height, info.width, 3) / 65535


# ------------------------------------------------------------------ Farbmathematik
def test_slog3_reference_points():
    assert abs(cs.linear_to_slog3_cv(0.18) - 420) < 0.01      # Mittelgrau 41 %
    assert abs(cs.linear_to_slog3_cv(0.0) - 95) < 0.01        # Schwarz
    assert abs(cs.linear_to_slog3_cv(0.9) - 598) < 0.2        # 90 % Weiß
    x = np.linspace(-0.01, 30, 2000)
    assert np.allclose(cs.slog3_cv_to_linear(cs.linear_to_slog3_cv(x)), x, atol=1e-9)


def test_gamut_matrix():
    ref = np.array([[1.6269474, -0.5401385, -0.0868089],
                    [-0.1785155, 1.4179409, -0.2394254],
                    [-0.0444361, -0.1959200, 1.2403561]])
    assert np.allclose(cs.SGAMUT3CINE_TO_REC709, ref, atol=1e-6)
    assert np.allclose(cs.SGAMUT3CINE_TO_REC709.sum(1), 1.0)   # Weiß bleibt Weiß


def test_look_properties():
    for name in config.PRESETS:
        p = config.look_params(name)
        stops = np.arange(-8, 9)
        sig = cs.linear_to_slog3(np.repeat((0.18 * 2.0 ** stops)[:, None], 3, 1))
        out = look.slog3_to_look(sig, p)
        assert np.all(np.diff(out.mean(1)) >= -1e-6), f"{name}: Tonkurve nicht monoton"
        mid = out[8].mean()
        assert 0.22 < mid < 0.42, f"{name}: Mittelgrau {mid:.3f} unplausibel"
        assert out[-1].min() > 0.9 and out[0].max() < 0.02
        skin = cs.linear_to_slog3(cs.apply_matrix(np.array([[0.42, 0.25, 0.17]]),
                                                  cs.REC709_TO_SGAMUT3CINE))
        r, g, b = look.slog3_to_look(skin, p)[0]
        assert r > g > b, f"{name}: Hautton nicht warm"
    m, d = (look.slog3_to_look(cs.linear_to_slog3(np.full((1, 3), 0.18)), config.look_params(n))[0].mean()
            for n in ("medium", "dark"))
    assert d < m, "Dark muss dunkler als Medium sein"


def test_cube_file():
    full, look_only = lut.generate("medium", 17)
    for f in (full, look_only):
        lines = f.read_text().splitlines()
        assert "LUT_3D_SIZE 17" in lines
        data = np.loadtxt([l for l in lines if l and (l[0].isdigit() or l[0] == "-")])
        assert data.shape == (17 ** 3, 3) and data.min() >= 0 and data.max() <= 1
    lut.generate("medium", 65)


# ------------------------------------------------------------------ Pipeline
def test_pipeline_matches_formula():
    src = _clip()
    out = TMP / "clean.mp4"
    pipeline.grade(src, out, pipeline.GradeOptions(preset="medium", halation=False, vignette=False))
    a, b = _frame(src), _frame(out)
    h, w = a.shape[:2]
    p = config.look_params("medium")
    for i in range(13):
        x, y = int(w * (0.05 + (i + 0.5) * 0.9 / 13)), int(h * 0.44)
        s = a[y - 3:y + 3, x - 3:x + 3].reshape(-1, 3).mean(0)
        o = b[y - 3:y + 3, x - 3:x + 3].reshape(-1, 3).mean(0)
        assert np.abs(o - look.slog3_to_look(s[None], p)[0]).max() < 1.5 / 255


def test_pipeline_all_options():
    src = _clip()
    for preset, codec, grain in (("light", "h264", True), ("dark", "h265", True)):
        out, prev = TMP / f"{preset}.mp4", TMP / f"{preset}_prev.mp4"
        res = pipeline.grade(src, out, pipeline.GradeOptions(preset=preset, grain=grain, codec=codec,
                                                             preview_path=prev))
        i, pi = pipeline.probe(out), pipeline.probe(prev)
        assert (i.width, i.height) == (1280, 720) and pi.height == 540 and i.has_audio
        assert abs(i.duration - 2.0) < 0.15
        meta = json.loads(subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_streams",
                                          "-of", "json", str(out)], capture_output=True).stdout)["streams"][0]
        assert meta["color_primaries"] == meta["color_transfer"] == meta["color_space"] == "bt709"
        assert meta["pix_fmt"] == ("yuv420p10le" if codec == "h265" else "yuv420p")
        print(f"    {preset}/{codec}/grain={grain}: {res.seconds:.1f} s, Encoder {res.encoder}")
    proxy = TMP / "proxy.mp4"
    pipeline.grade(src, proxy, pipeline.GradeOptions(proxy=True))
    assert pipeline.probe(proxy).height == 540


# ------------------------------------------------------------------ Web-App
def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _req(method, url, data=None, headers=None):
    r = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    with urllib.request.urlopen(r, timeout=60) as resp:
        return resp.status, dict(resp.headers), resp.read()


def test_webapp_end_to_end():
    src = _clip()
    port = _free_port()
    work = TMP / "work"
    env = {**os.environ, "SLOG3_WORK_DIR": str(work)}
    srv = subprocess.Popen([sys.executable, "-m", "slog3grade", "serve", "--host", "127.0.0.1",
                            "--port", str(port)], cwd=ROOT, env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                _req("GET", base + "/api/info"); break
            except OSError:
                time.sleep(0.2)
        st, _, html = _req("GET", base + "/")
        assert st == 200 and b"Oppenheimer" in html

        data = src.read_bytes()
        _, _, b = _req("POST", base + "/api/uploads", json.dumps({"filename": "C0001 Test.MP4",
                       "size": len(data)}).encode(), {"Content-Type": "application/json"})
        uid = json.loads(b)["id"]
        chunk = 8 * 1024                          # kleine Chunks -> viele Requests testen
        off = 0
        while off < len(data):
            _, _, b = _req("PUT", f"{base}/api/uploads/{uid}?offset={off}", data[off:off + chunk])
            off = json.loads(b)["received"]
        # Wiederholter Chunk (Retry nach Abbruch) darf nichts kaputt machen
        _req("PUT", f"{base}/api/uploads/{uid}?offset={off - chunk}", data[off - chunk:off])
        assert len(data) > 3 * chunk
        assert (work / "uploads" / f"{uid}.mp4").read_bytes() == data

        _, _, b = _req("POST", base + "/api/jobs", json.dumps({"upload_id": uid, "preset": "dark",
                       "grain": True, "codec": "h264"}).encode(), {"Content-Type": "application/json"})
        jid = json.loads(b)["id"]
        seen = set()
        for _ in range(600):
            j = json.loads(_req("GET", f"{base}/api/jobs/{jid}")[2])
            seen.add(j["state"])
            if j["state"] in ("done", "error"):
                break
            time.sleep(0.2)
        assert j["state"] == "done", j
        assert "running" in seen

        st, hdr, part = _req("GET", f"{base}/api/jobs/{jid}/preview", headers={"Range": "bytes=0-99"})
        assert st == 206 and len(part) == 100      # iOS braucht Range-Requests

        st, hdr, body = _req("GET", f"{base}/api/jobs/{jid}/download")
        assert st == 200 and body[4:8] == b"ftyp"
        assert "C0001%20Test_Oppenheimer_Dark_Grain_H264.mp4" in hdr["content-disposition"] \
            or "C0001 Test_Oppenheimer_Dark_Grain_H264.mp4" in hdr["content-disposition"]
        out = TMP / "web_download.mp4"
        out.write_bytes(body)
        assert pipeline.probe(out).width == 1280

        import slog3grade.webapp as w
        time.sleep(w.DELETE_DELAY_S + 2)
        left = list((work / "uploads").iterdir()) + list((work / "outputs").iterdir())
        assert not left, f"nicht gelöscht: {left}"
        try:
            _req("GET", f"{base}/api/jobs/{jid}/download")
            raise AssertionError("Download nach Löschen sollte 404 liefern")
        except urllib.error.HTTPError as e:
            assert e.code == 404
    finally:
        srv.terminate()
        out_txt = srv.communicate(timeout=10)[0]
    assert "Am Handy öffnen:  http://" in out_txt, out_txt
    print("    Server-Ausgabe:", " | ".join(l.strip() for l in out_txt.splitlines() if "http" in l))


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items(), key=lambda kv: 0) if n.startswith("test_")]
    failed = 0
    for name, fn in tests:
        t0 = time.time()
        try:
            fn()
            print(f"OK    {name}  ({time.time() - t0:.1f} s)")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"FAIL  {name}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} Tests bestanden. Testdateien: {TMP}")
    sys.exit(1 if failed else 0)
