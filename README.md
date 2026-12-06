# Master Deck

A mastering console for finished mixes (Suno, Udio, a DAW bounce). One engine, three ways in:
a local app, a server and a command line.

## Run it on this PC

Double-click `run.bat`. The first run sets up its own Python environment; after that it opens
`http://localhost:8790` in the browser. Audio is processed on this computer.

Drop a track, pick a preset, compare with **A** / **B** at matched loudness, adjust anything,
then **Export master** (WAV 24-bit, WAV 16-bit dithered, FLAC, MP3 320).

Changes are heard while the song plays. On tracks over 45 seconds a 30-second stretch at the
playhead renders first (about 2 seconds) and is patched into playback, marked PREVIEW on the
waveform; the full render follows and replaces it. The preview is placed and toned from the
whole track's measurements, so it is close to the final master, not identical. Export always
waits for the full render.

## Run it as a server

```
docker build -t master-deck .
docker run -p 8790:8790 -e MASTERDECK_API_KEY=choose-a-key -v masterdeck-data:/data master-deck
```

Or without Docker: `HOST=0.0.0.0 MASTERDECK_API_KEY=... python -m masterdeck.server`.

## Build a standalone app

On Windows, run `build_exe.bat` to create `dist\\MasterDeck.exe`. It bundles Python,
the web console, audio dependencies and FFmpeg; Python is not required on the target PC.

On macOS, run `chmod +x build_mac.sh run_mac.command && ./build_mac.sh` on a Mac to create
`dist/MasterDeck`. PyInstaller must build on macOS to produce a native Mac binary. Run it
with `./run_mac.command` or `./dist/MasterDeck`.

| Setting | Default | Meaning |
|---|---|---|
| `HOST`, `PORT` | `127.0.0.1`, `8790` | Any other host switches the console to server wording |
| `MASTERDECK_API_KEY` | none | When set, every `/api` call needs the header `X-API-Key` |
| `MASTERDECK_MAX_MB` | `300` | Largest upload |
| `MASTERDECK_TTL_HOURS` | `24` | Uploads and masters older than this are deleted |
| `MASTERDECK_WORKERS` | `2` | Masters rendered at the same time |
| `MASTERDECK_DATA` | `./data` | Working files; wiped at every start |

The job index lives in memory, so run one process (not several uvicorn workers) and put TLS in
front with a reverse proxy. The API is listed at `/api/docs`.

## Command line

```
.venv\Scripts\python -m masterdeck.cli song.wav --preset pop
.venv\Scripts\python -m masterdeck.cli *.wav --preset audiophile --format flac -o masters\
.venv\Scripts\python -m masterdeck.cli song.wav --lufs -14 --ceiling -1 -o out.wav
```

## What the chain does

1. **Cleanup**: rumble filter, mono bass, de-harsh (2.5 to 7 kHz) and shimmer tame (9 kHz up),
   both acting only while the band is hotter than its own norm.
2. **Tone**: auto-tone moves the long-term balance toward a target curve or a reference track
   (broad strokes only, never boosting above what the source holds), plus five manual EQ points.
3. **Dynamics**: a stereo-linked glue compressor and a three-band leveller with zero-phase splits.
4. **Colour and stereo**: oversampled soft saturation, mid/side width.
5. **Loudness**: a look-ahead true-peak limiter driven to the target (ITU-R BS.1770-4), with a
   guard that stops short rather than crush the track.

`tests/engine_check.py` checks the meter against the standard's reference values and runs every
preset on a synthetic mix.

## Limits

- One stereo file means mastering, not a mixdown: balances inside the mix cannot be changed.
- It cannot restore what a source lacks (a 16 kHz ceiling, baked-in clipping, generator artefacts).
- Platform reference levels in the console are a guide; services change them.
