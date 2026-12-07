"""Pay-per-use Master Deck API backed by S3 and DynamoDB."""
from __future__ import annotations

import json
import os
import shutil
import time
import uuid
from pathlib import Path

import boto3
import numpy as np
import soundfile as sf
from fastapi import Body, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.encoders import jsonable_encoder

from . import audiofile, chain, dsp, presets

REGION = os.environ.get("AWS_REGION", "us-east-2")
BUCKET = os.environ["MASTERDECK_BUCKET"]
TABLE = os.environ.get("MASTERDECK_TABLE", "master-deck-jobs")
API_KEY = os.environ.get("MASTERDECK_API_KEY", "")
DATA = Path("/tmp/masterdeck-cloud")
s3 = boto3.client("s3", region_name=REGION, endpoint_url=f"https://s3.{REGION}.amazonaws.com")
table = boto3.resource("dynamodb", region_name=REGION).Table(TABLE)

app = FastAPI(title="Master Deck", version=presets.VERSION, docs_url="/api/docs", redoc_url=None)


@app.middleware("http")
async def guard(request: Request, call_next):
    if API_KEY and request.url.path.startswith("/api/") and request.headers.get("x-api-key") != API_KEY:
        return JSONResponse({"detail": "An access key is required."}, status_code=401)
    return await call_next(request)


def _dump(value):
    return json.dumps(jsonable_encoder(value), separators=(",", ":"))


def _put(pk, kind, payload):
    table.put_item(Item={"pk": pk, "kind": kind, "payload": _dump(payload), "updated": int(time.time())})


def _get(pk):
    item = table.get_item(Key={"pk": pk}).get("Item")
    return json.loads(item["payload"]) if item else None


def _local_source(tid, key, suffix=""):
    DATA.mkdir(parents=True, exist_ok=True)
    path = DATA / f"{tid}{suffix or Path(key).suffix}"
    if not path.exists():
        s3.download_file(BUCKET, key, str(path))
    return path


def _upload_file(path, key):
    s3.upload_file(str(path), BUCKET, key)


def _stream(key, media_type, filename=None):
    obj = s3.get_object(Bucket=BUCKET, Key=key)
    headers = {"Content-Disposition": f'attachment; filename="{filename}"'} if filename else {}
    return StreamingResponse(obj["Body"].iter_chunks(1024 * 1024), media_type=media_type, headers=headers)


@app.get("/api/config")
def config():
    return {
        "version": presets.VERSION, "mode": "server", "max_mb": int(os.environ.get("MASTERDECK_MAX_MB", "300")),
        "defaults": presets.DEFAULTS, "presets": presets.PRESETS, "platforms": presets.PLATFORMS,
        "bands": dsp.BANDS.round(2).tolist(),
        "targets": [{"id": k, "name": v, "curve": presets.target_curve(k).round(2).tolist()} for k, v in presets.TARGET_NAMES.items()],
        "formats": [{"id": k, "label": v["label"]} for k, v in audiofile.FORMATS.items()],
    }


@app.post("/api/upload-url")
def upload_url(body: dict = Body(default={} )):
    name = Path(str(body.get("name") or "track.wav")).name
    kind = "refs" if body.get("kind") == "reference" else "incoming"
    token = uuid.uuid4().hex[:12]
    key = f"{kind}/{token}/{name}"
    url = s3.generate_presigned_url("put_object", Params={
        "Bucket": BUCKET, "Key": key, "ContentType": body.get("content_type") or "application/octet-stream"
    }, ExpiresIn=900)
    return {"id": token, "key": key, "url": url}


def _receive(file: UploadFile):
    ext = Path(file.filename or "").suffix.lower()
    if ext not in audiofile.EXTENSIONS:
        raise HTTPException(415, "That file type is not supported.")
    DATA.mkdir(parents=True, exist_ok=True)
    path = DATA / f"upload-{uuid.uuid4().hex}{ext}"
    with path.open("wb") as out:
        size = 0
        while chunk := file.file.read(1 << 20):
            size += len(chunk)
            if size > int(os.environ.get("MASTERDECK_MAX_MB", "300")) << 20:
                path.unlink(missing_ok=True)
                raise HTTPException(413, "File is too large.")
            out.write(chunk)
    return path


@app.post("/api/tracks")
def create_track(file: UploadFile = File(...)):
    tid = uuid.uuid4().hex[:12]
    path = _receive(file)
    try:
        x, fs, meta = audiofile.load(path)
        analysis = dsp.analyze(x, fs)
        source = path.with_suffix(path.suffix or ".wav")
        if source != path:
            shutil.copyfile(path, source)
        key = f"tracks/{tid}/source{path.suffix}"
        _upload_file(path, key)
    except Exception as exc:
        path.unlink(missing_ok=True)
        raise HTTPException(400, f"Could not read that file: {exc}.")
    item = {"id": tid, "name": Path(file.filename or "track").name, "fs": fs,
            "duration": round(len(x) / fs, 3), "meta": meta, "analysis": analysis,
            "notes": chain.diagnose(analysis), "source_key": key, "created": time.time()}
    _put(f"TRACK#{tid}", "track", item)
    path.unlink(missing_ok=True)
    return {k: item[k] for k in ("id", "name", "fs", "duration", "meta", "analysis", "notes")}


@app.post("/api/tracks/from-s3")
def create_track_from_s3(body: dict = Body(default={} )):
    tid = str(body.get("id") or uuid.uuid4().hex[:12])
    key = str(body.get("key") or "")
    name = Path(str(body.get("name") or "track.wav")).name
    if not key or not key.startswith("incoming/"):
        raise HTTPException(400, "Invalid upload reference.")
    path = _local_source(tid, key)
    try:
        x, fs, meta = audiofile.load(path)
        analysis = dsp.analyze(x, fs)
        permanent = f"tracks/{tid}/source{Path(key).suffix.lower()}"
        _upload_file(path, permanent)
    except Exception as exc:
        path.unlink(missing_ok=True)
        raise HTTPException(400, f"Could not read that file: {exc}.")
    item = {"id": tid, "name": name, "fs": fs, "duration": round(len(x) / fs, 3),
            "meta": meta, "analysis": analysis, "notes": chain.diagnose(analysis),
            "source_key": permanent, "created": time.time()}
    _put(f"TRACK#{tid}", "track", item)
    s3.delete_object(Bucket=BUCKET, Key=key)
    path.unlink(missing_ok=True)
    return {k: item[k] for k in ("id", "name", "fs", "duration", "meta", "analysis", "notes")}


@app.get("/api/tracks/{tid}/audio")
def track_audio(tid: str):
    track = _get(f"TRACK#{tid}")
    if not track:
        raise HTTPException(404, "That track is no longer on the server.")
    return _stream(track["source_key"], "audio/*")


@app.post("/api/references")
def create_reference(file: UploadFile = File(...)):
    rid = uuid.uuid4().hex[:12]
    path = _receive(file)
    try:
        x, fs, _ = audiofile.load(path)
        curve = dsp.ltas(x, fs)["db"]
    except Exception as exc:
        path.unlink(missing_ok=True)
        raise HTTPException(400, f"Could not read that reference: {exc}.")
    item = {"id": rid, "name": Path(file.filename or "reference").name, "curve": curve.tolist(), "created": time.time()}
    _put(f"REF#{rid}", "reference", item)
    path.unlink(missing_ok=True)
    return item


@app.post("/api/tracks/{tid}/master")
def start_master(tid: str, body: dict = Body(default={})):  # synchronous for the POC
    track = _get(f"TRACK#{tid}")
    if not track:
        raise HTTPException(404, "That track is no longer on the server.")
    jid = uuid.uuid4().hex[:12]
    job = {"id": jid, "track": tid, "status": "running", "stage": "Preparing", "progress": 0.0,
           "params": body.get("params") or {}, "reference": body.get("reference"), "created": time.time()}
    _put(f"JOB#{jid}", "job", job)
    try:
        src = _local_source(tid, track["source_key"])
        x, fs, _ = audiofile.load(src)
        ref = _get(f"REF#{job['reference']}") if job.get("reference") else None
        y, fs, info = chain.master(x, fs, job["params"], lambda stage, frac: None,
                                   reference=np.asarray(ref["curve"]) if ref else None)
        key = f"jobs/{jid}/master.wav"
        out = DATA / f"{jid}.wav"
        audiofile.save(out, y, fs, "wav32")
        _upload_file(out, key)
        out.unlink(missing_ok=True)
        job.update(status="done", stage="Done", progress=1.0, result=info, result_key=key, finished=time.time())
        _put(f"JOB#{jid}", "job", job)
    except Exception as exc:
        job.update(status="error", stage="Error", error=str(exc) or exc.__class__.__name__)
        _put(f"JOB#{jid}", "job", job)
        raise HTTPException(500, job["error"])
    return {"id": jid}


@app.get("/api/jobs/{jid}")
def job_status(jid: str):
    job = _get(f"JOB#{jid}")
    if not job:
        raise HTTPException(404, "That master is no longer on the server.")
    return {k: job.get(k) for k in ("id", "status", "stage", "progress", "result", "error")}


@app.post("/api/jobs/{jid}/cancel")
def cancel_job(jid: str):
    return {"ok": True}


@app.get("/api/jobs/{jid}/audio")
def job_audio(jid: str):
    job = _get(f"JOB#{jid}")
    if not job or job.get("status") != "done":
        raise HTTPException(409, "That master is not finished yet.")
    return _stream(job["result_key"], "audio/wav")


@app.get("/api/jobs/{jid}/audio-url")
def job_audio_url(jid: str):
    job = _get(f"JOB#{jid}")
    if not job or job.get("status") != "done":
        raise HTTPException(409, "That master is not finished yet.")
    return {"url": s3.generate_presigned_url(
        "get_object",
        Params={"Bucket": BUCKET, "Key": job["result_key"]},
        ExpiresIn=900,
    )}


@app.get("/api/jobs/{jid}/download")
def job_download(jid: str, format: str = "wav24"):
    job = _get(f"JOB#{jid}")
    spec = audiofile.FORMATS.get(format)
    if not job or job.get("status") != "done" or not spec:
        raise HTTPException(400, "That export is not available.")
    src = _local_source(jid, job["result_key"], ".wav")
    out = DATA / f"{jid}-{format}{spec['ext']}"
    if not out.exists():
        y, fs = sf.read(str(src), dtype="float64", always_2d=True)
        audiofile.save(out, y, fs, format)
        _upload_file(out, f"jobs/{jid}/export_{format}{spec['ext']}")
    track = _get(f"TRACK#{job['track']}") or {}
    filename = f"{Path(track.get('name') or 'track').stem}_master{spec['ext']}"
    return _stream(f"jobs/{jid}/export_{format}{spec['ext']}", spec["mime"], filename)


@app.get("/api/jobs/{jid}/download-url")
def job_download_url(jid: str, format: str = "wav24"):
    job = _get(f"JOB#{jid}")
    spec = audiofile.FORMATS.get(format)
    if not job or job.get("status") != "done" or not spec:
        raise HTTPException(400, "That export is not available.")
    src = _local_source(jid, job["result_key"], ".wav")
    key = f"jobs/{jid}/export_{format}{spec['ext']}"
    out = DATA / f"{jid}-{format}{spec['ext']}"
    if not out.exists():
        y, fs = sf.read(str(src), dtype="float64", always_2d=True)
        audiofile.save(out, y, fs, format)
        _upload_file(out, key)
    track = _get(f"TRACK#{job['track']}") or {}
    filename = f"{Path(track.get('name') or 'track').stem}_master{spec['ext']}"
    return {"url": s3.generate_presigned_url(
        "get_object",
        Params={"Bucket": BUCKET, "Key": key, "ResponseContentType": spec["mime"],
                "ResponseContentDisposition": f'attachment; filename="{filename}"'},
        ExpiresIn=900,
    ), "filename": filename}


app.mount("/", StaticFiles(directory=Path(__file__).resolve().parent.parent / "web", html=True), name="web")
