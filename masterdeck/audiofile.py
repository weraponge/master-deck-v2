"""Reading and writing audio files."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import numpy as np
import soundfile as sf

try:
    import imageio_ffmpeg
except ImportError:  # pragma: no cover - only used when the optional bundle is absent
    imageio_ffmpeg = None

EXTENSIONS = (".wav", ".flac", ".aif", ".aiff", ".mp3", ".ogg", ".m4a", ".aac")
FORMATS = {
    "wav24": {"label": "WAV 24-bit", "ext": ".wav", "mime": "audio/wav"},
    "wav16": {"label": "WAV 16-bit (dithered)", "ext": ".wav", "mime": "audio/wav"},
    "flac": {"label": "FLAC 24-bit", "ext": ".flac", "mime": "audio/flac"},
    "mp3": {"label": "MP3 320 kbps", "ext": ".mp3", "mime": "audio/mpeg"},
    "wav32": {"label": "WAV 32-bit float", "ext": ".wav", "mime": "audio/wav"},
}
_BITS = {"PCM_16": 16, "PCM_24": 24, "PCM_32": 32, "FLOAT": 32, "DOUBLE": 64, "PCM_S8": 8, "PCM_U8": 8}


def ffmpeg() -> str | None:
    if imageio_ffmpeg is not None:
        try:
            return imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            pass
    return shutil.which("ffmpeg")


def load(path: str | Path, max_minutes: float = 20.0, start: int = 0, frames: int = -1):
    """Returns (stereo float64 audio, sample rate, meta). Falls back to ffmpeg for odd formats.

    start and frames read only a window of the file.
    """
    path = Path(path)
    meta = {"converted": None}
    try:
        info = sf.info(str(path))
    except Exception:
        exe = ffmpeg()
        if not exe:
            raise ValueError("this format needs ffmpeg, which is not installed")
        conv = path.with_name(path.stem + "_decoded.wav")
        run = subprocess.run([exe, "-v", "error", "-y", "-i", str(path), "-vn", "-c:a", "pcm_f32le", str(conv)],
                             capture_output=True, text=True)
        if run.returncode != 0 or not conv.exists():
            raise ValueError("the file could not be decoded")
        meta["converted"] = str(conv)
        path = conv
        info = sf.info(str(path))
    if info.frames / info.samplerate > max_minutes * 60:
        raise ValueError(f"tracks longer than {max_minutes:.0f} minutes are not supported")
    if info.frames < info.samplerate // 2:
        raise ValueError("the file is shorter than half a second")
    x, fs = sf.read(str(path), start=start, frames=frames, dtype="float64", always_2d=True)
    meta.update({"format": info.format, "subtype": info.subtype, "channels": info.channels,
                 "bits": _BITS.get(info.subtype), "lossy": info.format in ("MP3", "OGG") or bool(meta["converted"])})
    if x.shape[1] == 1:
        x = np.repeat(x, 2, axis=1)
    elif x.shape[1] > 2:
        x = np.ascontiguousarray(x[:, :2])
    return x, int(fs), meta


def save(path: str | Path, y: np.ndarray, fs: int, fmt: str = "wav24") -> Path:
    path = Path(path)
    if fmt == "wav32":
        sf.write(str(path), y.astype(np.float32), fs, subtype="FLOAT")
    elif fmt == "wav24":
        sf.write(str(path), np.clip(y, -1.0, 1.0), fs, subtype="PCM_24")
    elif fmt == "wav16":
        rng = np.random.default_rng()
        dither = (rng.random(y.shape) - rng.random(y.shape)) / 32768.0  # TPDF, 2 LSB peak to peak
        sf.write(str(path), np.clip(y + dither, -1.0, 1.0), fs, subtype="PCM_16")
    elif fmt == "flac":
        sf.write(str(path), np.clip(y, -1.0, 1.0), fs, format="FLAC", subtype="PCM_24")
    elif fmt == "mp3":
        exe = ffmpeg()
        if exe:
            tmp = path.with_suffix(".tmp.wav")
            sf.write(str(tmp), np.clip(y, -1.0, 1.0), fs, subtype="PCM_24")
            cmd = [exe, "-v", "error", "-y", "-i", str(tmp), "-c:a", "libmp3lame", "-b:a", "320k"]
            if fs > 48000:
                cmd += ["-ar", "48000"]
            run = subprocess.run(cmd + [str(path)], capture_output=True, text=True)
            tmp.unlink(missing_ok=True)
            if run.returncode != 0:
                raise ValueError("MP3 encoding failed")
        else:
            sf.write(str(path), np.clip(y, -1.0, 1.0), fs, format="MP3", subtype="MPEG_LAYER_III",
                     compression_level=0.0, bitrate_mode="CONSTANT")
    else:
        raise ValueError(f"unknown format: {fmt}")
    return path
