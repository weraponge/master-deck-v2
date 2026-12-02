"""Master files from the command line.

    python -m masterdeck.cli song.wav                       -> song_master.wav
    python -m masterdeck.cli *.wav --preset pop --format flac
    python -m masterdeck.cli song.wav --lufs -16 --ceiling -1 -o out.wav
"""
from __future__ import annotations

import argparse
import glob
import sys
import time
from pathlib import Path

from . import audiofile, chain, presets


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="masterdeck", description="Master audio files for streaming.")
    ap.add_argument("inputs", nargs="+", help="audio files (wildcards allowed)")
    ap.add_argument("-o", "--output", help="output file (one input) or folder")
    ap.add_argument("--preset", default="universal", choices=[p["id"] for p in presets.PRESETS])
    ap.add_argument("--lufs", type=float, help="target loudness, overrides the preset")
    ap.add_argument("--ceiling", type=float, help="true-peak ceiling in dBTP, overrides the preset")
    ap.add_argument("--intensity", type=float, default=1.0, help="0 to 1.5: scales every amount")
    ap.add_argument("--rate", type=int, default=0, choices=presets.SAMPLE_RATES, help="output sample rate")
    ap.add_argument("--format", default="wav24", choices=list(audiofile.FORMATS))
    args = ap.parse_args(argv)

    files = [f for pattern in args.inputs for f in (glob.glob(pattern) or [pattern])]
    params = presets.preset_params(args.preset)
    params.update(intensity=args.intensity, sample_rate=args.rate)
    if args.lufs is not None:
        params["target_lufs"] = args.lufs
    if args.ceiling is not None:
        params["ceiling"] = args.ceiling
    ext = audiofile.FORMATS[args.format]["ext"]
    failed = 0
    for f in files:
        src = Path(f)
        if args.output and len(files) == 1 and not Path(args.output).is_dir():
            dest = Path(args.output)
        else:
            dest = (Path(args.output) if args.output else src.parent) / f"{src.stem}_master{ext}"
        try:
            t0 = time.time()
            x, fs, _ = audiofile.load(src)
            y, fs, info = chain.master(x, fs, params)
            audiofile.save(dest, y, fs, args.format)
            a, lim = info["analysis"], info["limiter"]
            print(f"{src.name} -> {dest.name}: {a['lufs']:.1f} LUFS, {a['true_peak']:+.2f} dBTP, "
                  f"range {a['lra']:.1f} LU, limiting {lim['depth']:.1f} dB ({time.time() - t0:.1f} s)")
            for n in info["notes"]:
                if n["level"] == "warn":
                    print("  note:", n["text"])
        except Exception as exc:
            failed += 1
            print(f"{src.name}: failed: {exc}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
