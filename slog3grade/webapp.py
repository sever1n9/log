"""Web-App fürs Handy im Heimnetz (FastAPI, ein HTML-Frontend).

Ablauf:  Upload in Chunks (PUT, direkt auf die Platte gestreamt)
      -> Job in Warteschlange (ein Worker, damit die CPU/GPU nicht überläuft)
      -> ffmpeg-Pipeline erzeugt Master + 540p-Vorschau in EINEM Durchlauf
      -> Vorschau im Browser, Download
      -> nach vollständigem Download werden Quelle, Master und Vorschau gelöscht
      -> Aufräumer löscht zusätzlich alles, was älter als FILE_TTL_HOURS ist
"""
from __future__ import annotations

import os
import queue
import re
import shutil
import socket
import threading
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from starlette.background import BackgroundTask

from . import config, lut, pipeline

WORK_DIR = Path(os.environ.get("SLOG3_WORK_DIR", config.ROOT / "work"))
UPLOAD_DIR = WORK_DIR / "uploads"
OUTPUT_DIR = WORK_DIR / "outputs"
FILE_TTL_HOURS = float(os.environ.get("SLOG3_TTL_HOURS", "6"))
DELETE_DELAY_S = 30          # Gnadenfrist nach dem Download (falls der Browser nochmal fragt)
MAX_UPLOAD_BYTES = int(os.environ.get("SLOG3_MAX_UPLOAD_GB", "64")) * 1024**3
ID_RE = re.compile(r"^[0-9a-f]{32}$")

@asynccontextmanager
async def lifespan(_app: FastAPI):
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    lut.ensure_luts()
    threading.Thread(target=_worker, daemon=True, name="grader").start()
    threading.Thread(target=_janitor, daemon=True, name="janitor").start()
    yield


app = FastAPI(title="S-Log3 Oppenheimer Grader", lifespan=lifespan)
STATIC = Path(__file__).parent / "static"


# ------------------------------------------------------------------ Zustand
@dataclass
class Upload:
    id: str
    filename: str
    size: int
    path: Path
    created: float = field(default_factory=time.time)
    received: int = 0


@dataclass
class Job:
    id: str
    upload_id: str
    preset: str
    grain: bool
    codec: str
    output: Path
    preview: Path
    download_name: str
    state: str = "queued"        # queued | running | done | error | deleted
    progress: float = 0.0
    error: str = ""
    encoder: str = ""
    seconds: float = 0.0
    created: float = field(default_factory=time.time)
    cancel: bool = False


uploads: dict[str, Upload] = {}
jobs: dict[str, Job] = {}
lock = threading.Lock()
work_queue: "queue.Queue[str]" = queue.Queue()


def _safe_stem(name: str) -> str:
    stem = Path(name).stem
    stem = re.sub(r"[^\w\-. ]+", "_", stem, flags=re.UNICODE).strip(" ._") or "clip"
    return stem[:80]


def _unlink(*paths: Path) -> None:
    for p in paths:
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass


def _delete_job(job_id: str) -> None:
    with lock:
        job = jobs.get(job_id)
        if not job:
            return
        job.cancel = True
        job.state = "deleted"
        _unlink(job.output, job.preview)
        # Quelle löschen, wenn kein anderer offener Job sie noch braucht
        still_used = any(j.upload_id == job.upload_id and j.id != job.id
                         and j.state in ("queued", "running", "done") for j in jobs.values())
        up = uploads.get(job.upload_id)
        if up and not still_used:
            _unlink(up.path)
            uploads.pop(up.id, None)


def _get_job(job_id: str) -> Job:
    if not ID_RE.match(job_id) or job_id not in jobs:
        raise HTTPException(404, "Job nicht gefunden (evtl. schon gelöscht).")
    return jobs[job_id]


# ------------------------------------------------------------------ Worker
def _worker() -> None:
    while True:
        job_id = work_queue.get()
        job = jobs.get(job_id)
        if not job or job.cancel:
            continue
        up = uploads.get(job.upload_id)
        if not up or not up.path.exists():
            job.state, job.error = "error", "Quelldatei fehlt."
            continue
        job.state = "running"

        def prog(f: float, j: Job = job) -> None:
            j.progress = f

        try:
            res = pipeline.grade(
                up.path, job.output,
                pipeline.GradeOptions(preset=job.preset, grain=job.grain, codec=job.codec,
                                      preview_path=job.preview),
                progress=prog, cancel=lambda j=job: j.cancel)
            job.encoder, job.seconds = res.encoder, res.seconds
            job.progress, job.state = 1.0, "done"
        except Exception as e:  # noqa: BLE001 – Fehler in die UI durchreichen
            if job.state != "deleted":
                job.state, job.error = "error", str(e)[-800:]
            _unlink(job.output, job.preview)


def _janitor() -> None:
    while True:
        time.sleep(300)
        cutoff = time.time() - FILE_TTL_HOURS * 3600
        for j in list(jobs.values()):
            if j.created < cutoff and j.state != "running":
                _delete_job(j.id)
                jobs.pop(j.id, None)
        for u in list(uploads.values()):
            if u.created < cutoff and not any(j.upload_id == u.id for j in jobs.values()):
                _unlink(u.path)
                uploads.pop(u.id, None)
        # Verwaiste Dateien (z.B. nach Neustart des Servers)
        for d in (UPLOAD_DIR, OUTPUT_DIR):
            for f in d.glob("*"):
                if f.stat().st_mtime < cutoff:
                    _unlink(f)


# ------------------------------------------------------------------ API
@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})


@app.get("/api/info")
def info() -> dict:
    return {"presets": list(config.PRESETS), "encoder": pipeline.detect_hw(),
            "max_upload_bytes": MAX_UPLOAD_BYTES}


class UploadIn(BaseModel):
    filename: str
    size: int


@app.post("/api/uploads")
def create_upload(body: UploadIn) -> dict:
    if body.size <= 0 or body.size > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "Datei zu groß oder leer.")
    free = shutil.disk_usage(UPLOAD_DIR).free
    if free < body.size * 2.5:      # Quelle + Master + Vorschau + Reserve
        raise HTTPException(507, f"Zu wenig Speicher frei ({free / 1e9:.1f} GB).")
    uid = uuid.uuid4().hex
    path = UPLOAD_DIR / f"{uid}{Path(body.filename).suffix.lower()[:8]}"
    path.touch()
    uploads[uid] = Upload(uid, body.filename, body.size, path)
    return {"id": uid}


@app.put("/api/uploads/{uid}")
async def upload_chunk(uid: str, request: Request, offset: int = 0) -> dict:
    """Ein Chunk wird roh (ohne multipart) direkt auf die Platte gestreamt.

    Der Server merkt sich nur die bisher empfangene Länge. Ein wiederholter
    Chunk (gleicher offset nach Verbindungsabbruch) überschreibt sauber.
    """
    if not ID_RE.match(uid) or uid not in uploads:
        raise HTTPException(404, "Upload unbekannt.")
    up = uploads[uid]
    if offset < 0 or offset > up.received:
        raise HTTPException(409, f"Erwarte offset <= {up.received}.")
    written = 0
    with open(up.path, "r+b") as fh:
        fh.seek(offset)
        async for chunk in request.stream():
            if offset + written + len(chunk) > up.size:
                raise HTTPException(413, "Mehr Daten als angekündigt.")
            fh.write(chunk)
            written += len(chunk)
        fh.truncate(offset + written)
    up.received = offset + written
    return {"received": up.received, "complete": up.received == up.size}


class JobIn(BaseModel):
    upload_id: str
    preset: str = "medium"
    grain: bool = False
    codec: str = "h264"


@app.post("/api/jobs")
def create_job(body: JobIn) -> dict:
    up = uploads.get(body.upload_id)
    if not up:
        raise HTTPException(404, "Upload unbekannt.")
    if up.received != up.size:
        raise HTTPException(409, "Upload ist noch nicht vollständig.")
    if body.preset not in config.PRESETS or body.codec not in ("h264", "h265"):
        raise HTTPException(422, "Ungültiges Preset oder Codec.")
    jid = uuid.uuid4().hex
    name = f"{_safe_stem(up.filename)}_Oppenheimer_{body.preset.capitalize()}" \
           f"{'_Grain' if body.grain else ''}_{body.codec.upper()}.mp4"
    job = Job(jid, up.id, body.preset, body.grain, body.codec,
              OUTPUT_DIR / f"{jid}.mp4", OUTPUT_DIR / f"{jid}_preview.mp4", name)
    jobs[jid] = job
    work_queue.put(jid)
    return {"id": jid}


@app.get("/api/jobs/{jid}")
def job_status(jid: str) -> dict:
    j = _get_job(jid)
    pos = None
    if j.state == "queued":
        pos = sum(1 for o in jobs.values() if o.state == "queued" and o.created < j.created) + 1
    return {"id": j.id, "state": j.state, "progress": round(j.progress, 4), "error": j.error,
            "name": j.download_name, "encoder": j.encoder, "seconds": round(j.seconds, 1),
            "queue_position": pos,
            "size": j.output.stat().st_size if j.state == "done" and j.output.exists() else None}


@app.get("/api/jobs/{jid}/preview")
def job_preview(jid: str) -> FileResponse:
    j = _get_job(jid)
    if j.state != "done" or not j.preview.exists():
        raise HTTPException(404, "Vorschau nicht verfügbar.")
    return FileResponse(j.preview, media_type="video/mp4")  # unterstützt Range (iOS!)


def _schedule_delete(jid: str) -> None:
    t = threading.Timer(DELETE_DELAY_S, _delete_job, args=(jid,))
    t.daemon = True
    t.start()


@app.get("/api/jobs/{jid}/download")
def job_download(jid: str, request: Request) -> FileResponse:
    j = _get_job(jid)
    if j.state != "done" or not j.output.exists():
        raise HTTPException(404, "Datei nicht (mehr) verfügbar.")
    rng = request.headers.get("range", "")
    full = not rng or re.fullmatch(r"bytes=0-(\d*)", rng.strip()) is not None and (
        rng.strip().endswith("-") or int(rng.split("-")[1]) >= j.output.stat().st_size - 1)
    # Gelöscht wird erst, wenn die komplette Datei ausgeliefert wurde
    task = BackgroundTask(_schedule_delete, jid) if full else None
    return FileResponse(j.output, media_type="video/mp4", filename=j.download_name, background=task)


@app.delete("/api/jobs/{jid}")
def job_delete(jid: str) -> JSONResponse:
    _get_job(jid)
    _delete_job(jid)
    return JSONResponse({"deleted": True})


# ------------------------------------------------------------------ Start
def lan_ip() -> str:
    """IP im Heimnetz ermitteln (es wird nichts gesendet, nur die Route gewählt)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def serve(host: str = "0.0.0.0", port: int = 8000) -> None:
    import uvicorn

    if not pipeline.ffmpeg_available():
        raise SystemExit("ffmpeg/ffprobe nicht gefunden. Bitte installieren (siehe README).")
    lut.ensure_luts()
    enc = pipeline.detect_hw()
    print("\n  S-Log3 Oppenheimer Grader")
    print(f"  Encoder: {enc}")
    print(f"  Am Handy öffnen:  http://{lan_ip()}:{port}")
    print(f"  Lokal:            http://127.0.0.1:{port}\n  Beenden mit Strg+C\n")
    uvicorn.run(app, host=host, port=port, log_level="warning")
