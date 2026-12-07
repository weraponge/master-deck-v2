"""Master Deck server: the same engine behind a small HTTP API, plus the web console.

Local use:   python -m masterdeck.server        (binds 127.0.0.1:8790)
Server use:  HOST=0.0.0.0 MASTERDECK_API_KEY=... python -m masterdeck.server
"""
from __future__ import annotations

import mimetypes
import os
import re
import shutil
import sys
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import soundfile as sf
from fastapi import Body, FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import audiofile, chain, dsp, presets

# PyInstaller extracts bundled assets under _MEIPASS at runtime.  In a source
# checkout, keep the original project-root behavior.
ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
WEB = ROOT / "web"
# Vercel functions have a read-only project filesystem; /tmp is the writable
# scratch area for request-scoped uploads and render outputs.
DEFAULT_DATA = Path("/tmp/masterdeck-data") if os.environ.get("VERCEL") == "1" else ROOT / "data"
DATA = Path(os.environ.get("MASTERDECK_DATA", DEFAULT_DATA))
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8790"))
API_KEY = os.environ.get("MASTERDECK_API_KEY", "")
MAX_MB = int(os.environ.get("MASTERDECK_MAX_MB", "300"))
TTL_HOURS = float(os.environ.get("MASTERDECK_TTL_HOURS", "24"))
MODE = "server" if os.environ.get("VERCEL") == "1" else ("local" if HOST in ("127.0.0.1", "localhost", "::1") else "server")

mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")

TRACKS: dict[str, dict] = {}
REFS: dict[str, dict] = {}
JOBS: dict[str, dict] = {}
POOL = ThreadPoolExecutor(max_workers=int(os.environ.get("MASTERDECK_WORKERS", "2")))
PREVIEW_POOL = ThreadPoolExecutor(max_workers=2)  # short windows never queue behind full renders


class Cancelled(Exception):
    pass

app = FastAPI(title="Master Deck", version=presets.VERSION, docs_url="/api/docs", redoc_url=None,
              openapi_url="/api/openapi.json")


@app.middleware("http")
async def guard(request, call_next):
    if API_KEY and request.url.path.startswith("/api/") and request.headers.get("x-api-key") != API_KEY:
        return JSONResponse({"detail": "An access key is required."}, status_code=401)
    return await call_next(request)


def _receive(file: UploadFile, folder: Path) -> Path:
    ext = Path(file.filename or "").suffix.lower()
    if ext not in audiofile.EXTENSIONS:
        raise HTTPException(415, "That file type is not supported. Use WAV, FLAC, AIFF, MP3, OGG or M4A.")
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / ("source" + ext)
    size = 0
    with dest.open("wb") as out:
        while chunk := file.file.read(1 << 20):
            size += len(chunk)
            if size > MAX_MB << 20:
                out.close()
                shutil.rmtree(folder, ignore_errors=True)
                raise HTTPException(413, f"Files over {MAX_MB} MB are not accepted.")
            out.write(chunk)
    return dest


def _load_upload(file: UploadFile, kind: str):
    uid = uuid.uuid4().hex[:12]
    folder = DATA / kind / uid
    src = _receive(file, folder)
    try:
        x, fs, meta = audiofile.load(src)
    except Exception as exc:
        shutil.rmtree(folder, ignore_errors=True)
        raise HTTPException(400, f"Could not read that file: {exc}.")
    return uid, src, x, fs, meta


def _public(t: dict) -> dict:
    return {k: t[k] for k in ("id", "name", "fs", "duration", "meta", "analysis", "notes")}


@app.get("/api/config")
def config():
    return {
        "version": presets.VERSION, "mode": MODE, "max_mb": MAX_MB,
        "defaults": presets.DEFAULTS, "presets": presets.PRESETS, "platforms": presets.PLATFORMS,
        "bands": dsp.BANDS.round(2).tolist(),
        "targets": [{"id": k, "name": v, "curve": presets.target_curve(k).round(2).tolist()}
                    for k, v in presets.TARGET_NAMES.items()],
        "formats": [{"id": k, "label": v["label"]} for k, v in audiofile.FORMATS.items()],
    }


@app.post("/api/tracks")
def create_track(file: UploadFile = File(...)):
    tid, src, x, fs, meta = _load_upload(file, "tracks")
    analysis = dsp.analyze(x, fs)
    path = meta.pop("converted") or str(src)  # a decoded copy, when one was needed, serves every later read
    TRACKS[tid] = {
        "id": tid, "name": Path(file.filename or "track").name, "path": path,
        "play_path": path, "fs": fs, "duration": round(len(x) / fs, 3),
        "meta": meta, "analysis": analysis, "notes": chain.diagnose(analysis), "created": time.time(),
    }
    return _public(TRACKS[tid])


@app.get("/api/tracks/{tid}/audio")
def track_audio(tid: str):
    t = TRACKS.get(tid)
    if not t:
        raise HTTPException(404, "That track is no longer on the server. Open the file again.")
    play = Path(t["play_path"])
    if play.suffix.lower() not in (".wav", ".flac", ".mp3", ".ogg"):  # browsers cannot decode the rest
        wav = play.with_name("playback.wav")
        if not wav.exists():
            x, fs, _ = audiofile.load(t["path"])
            audiofile.save(wav, x, fs, "wav32")
        t["play_path"] = str(wav)
        play = wav
    return FileResponse(play)


@app.post("/api/references")
def create_reference(file: UploadFile = File(...)):
    rid, src, x, fs, _ = _load_upload(file, "refs")
    spec = dsp.ltas(x, fs)["db"]
    shutil.rmtree(src.parent, ignore_errors=True)  # only the spectrum is kept
    REFS[rid] = {"id": rid, "name": Path(file.filename or "reference").name, "curve": spec, "created": time.time()}
    return {"id": rid, "name": REFS[rid]["name"], "curve": spec.round(2).tolist()}


def _run(jid: str):
    job = JOBS[jid]
    track = TRACKS[job["track"]]
    try:
        def note(stage, frac):
            if job.get("cancel"):
                raise Cancelled()
            job["stage"], job["progress"] = stage, round(float(frac), 3)

        note("Preparing", 0.0)
        job["status"] = "running"
        ref = REFS.get(job["reference"] or "", {}).get("curve")
        win = job["window"]
        if win:
            # a short window around the playhead, with run-in and run-out that are trimmed off
            fs0, dur = track["fs"], track["duration"]
            start = min(max(0.0, float(win.get("start", 0.0))), max(0.0, dur - 1.0))
            length = min(max(5.0, float(win.get("length", 30.0))), 120.0, dur - start)
            a, b = max(0.0, start - 2.0), min(dur, start + length + 0.5)
            x, fs, _ = audiofile.load(track["path"], start=int(a * fs0), frames=int((b - a) * fs0))
            whole = track["analysis"]
            y, fs, info = chain.master(x, fs, job["params"], note, reference=ref, context={
                "level": whole["lufs"], "spectrum": whole["spectrum"], "bandwidth": whole["bandwidth"]})
            first = int(round((start - a) * fs))
            y = y[first:first + int(round(length * fs))]
            info.update(start=round(start, 4), length=round(len(y) / fs, 4))
        else:
            x, fs, _ = audiofile.load(track["path"])
            y, fs, info = chain.master(x, fs, job["params"], note, reference=ref)
        folder = DATA / "jobs" / jid
        folder.mkdir(parents=True, exist_ok=True)
        audiofile.save(folder / "master.wav", y, fs, "wav32")
        job.update(status="done", stage="Done", progress=1.0, result=info, finished=time.time())
        done = sorted((j for j in JOBS.values() if j["track"] == job["track"] and j["status"] == "done"
                       and bool(j["window"]) == bool(win)), key=lambda j: j["finished"])
        for old in done[:-2]:  # keep the newest two of each kind: the console may still be fetching
            shutil.rmtree(DATA / "jobs" / old["id"], ignore_errors=True)
            JOBS.pop(old["id"], None)
    except Cancelled:
        job.update(status="cancelled", stage="Cancelled")
    except Exception as exc:
        traceback.print_exc(file=sys.stderr)
        job.update(status="error", error=str(exc) or exc.__class__.__name__)


@app.post("/api/tracks/{tid}/master")
def start_master(tid: str, body: dict = Body(default={})):
    if tid not in TRACKS:
        raise HTTPException(404, "That track is no longer on the server. Open the file again.")
    jid = uuid.uuid4().hex[:12]
    window = body.get("window") if isinstance(body.get("window"), dict) else None
    JOBS[jid] = {"id": jid, "track": tid, "status": "queued", "stage": "Queued", "progress": 0.0,
                 "params": body.get("params") or {}, "reference": body.get("reference"), "window": window,
                 "created": time.time()}
    (PREVIEW_POOL if window else POOL).submit(_run, jid)
    return {"id": jid}


@app.post("/api/jobs/{jid}/cancel")
def cancel_job(jid: str):
    job = JOBS.get(jid)
    if job and job["status"] in ("queued", "running"):
        job["cancel"] = True  # the render stops at its next stage
    return {"ok": True}


def _job(jid: str, done: bool = False) -> dict:
    job = JOBS.get(jid)
    if not job:
        raise HTTPException(404, "That master is no longer on the server. Render it again.")
    if done and job["status"] != "done":
        raise HTTPException(409, "That master is not finished yet.")
    return job


@app.get("/api/jobs/{jid}")
def job_status(jid: str):
    job = _job(jid)
    return {k: job.get(k) for k in ("id", "status", "stage", "progress", "result", "error")}


@app.get("/api/jobs/{jid}/audio")
def job_audio(jid: str):
    _job(jid, done=True)
    return FileResponse(DATA / "jobs" / jid / "master.wav", media_type="audio/wav")


@app.get("/api/jobs/{jid}/download")
def job_download(jid: str, format: str = "wav24"):
    job = _job(jid, done=True)
    spec = audiofile.FORMATS.get(format)
    if not spec:
        raise HTTPException(400, "Unknown export format.")
    if job["window"]:
        raise HTTPException(400, "A preview cannot be exported. Wait for the full render.")
    folder = DATA / "jobs" / jid
    out = folder / f"export_{format}{spec['ext']}"
    if not out.exists():
        y, fs = sf.read(str(folder / "master.wav"), dtype="float64", always_2d=True)
        try:
            audiofile.save(out, y, fs, format)
        except Exception as exc:
            raise HTTPException(500, f"Export failed: {exc}.")
    stem = re.sub(r'[\\/:*?"<>|]+', " ", Path(TRACKS[job["track"]]["name"]).stem).strip() or "track"
    name = f"{stem} (Master {job['result']['analysis']['lufs']:.1f} LUFS){spec['ext']}"
    return FileResponse(out, media_type=spec["mime"], filename=name)


def _sweep():
    while True:
        time.sleep(1800)
        cutoff = time.time() - TTL_HOURS * 3600
        for store, kind in ((TRACKS, "tracks"), (JOBS, "jobs"), (REFS, "refs")):
            for key in [k for k, v in store.items() if v["created"] < cutoff]:
                shutil.rmtree(DATA / kind / key, ignore_errors=True)
                store.pop(key, None)


app.mount("/", StaticFiles(directory=WEB, html=True), name="web")


def main():
    import uvicorn

    shutil.rmtree(DATA, ignore_errors=True)  # the index lives in memory: old files are orphans
    DATA.mkdir(parents=True, exist_ok=True)
    threading.Thread(target=_sweep, daemon=True).start()
    shown = "localhost" if MODE == "local" else HOST
    print(f"\n  Master Deck {presets.VERSION} ({MODE})  ->  http://{shown}:{PORT}\n", flush=True)
    if MODE == "local" and os.environ.get("MASTERDECK_OPEN") == "1":
        import webbrowser

        threading.Timer(1.2, webbrowser.open, [f"http://localhost:{PORT}"]).start()
    uvicorn.run(app, host=HOST, port=PORT, log_level="warning")


if __name__ == "__main__":
    main()
