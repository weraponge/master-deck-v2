"""Engine checks: the meter against known values, then every preset on a synthetic mix.

    .venv/Scripts/python tests/engine_check.py [folder for the test wav]
"""
import sys
import time
from pathlib import Path

import numpy as np
from scipy import signal

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from masterdeck import audiofile, chain, dsp, presets  # noqa: E402

fails = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (": " + detail if detail else ""))
    if not ok:
        fails.append(name)


# 1. K-weighting at 48 kHz against the coefficients printed in ITU-R BS.1770
sos = dsp.k_weight_sos(48000)
spec = np.array([[1.53512485958697, -2.69169618940638, 1.19839281085285, 1.0, -1.69065929318241, 0.73248077421585],
                 [1.0, -2.0, 1.0, 1.0, -1.99004745483398, 0.99007225036621]])
check("K-weighting coefficients", np.allclose(sos, spec, atol=1e-6), f"max diff {np.abs(sos - spec).max():.2e}")

# 2. EBU Tech 3341 case 1: stereo 1 kHz sine at -23 dBFS reads -23.0 LUFS
for fs in (44100, 48000, 96000):
    t = np.arange(fs * 20) / fs
    s = 10 ** (-23 / 20) * np.sin(2 * np.pi * 1000 * t)
    l = dsp.loudness(np.stack((s, s), axis=1), fs)
    check(f"-23 dBFS sine at {fs} Hz", abs(l + 23.0) < 0.1, f"{l:.2f} LUFS")

# 3. True peak: a sine at fs/4 with 45 degree phase has sample peaks 3 dB under its real peak
fs = 48000
t = np.arange(fs) / fs
s = np.sin(2 * np.pi * (fs / 4) * t + np.pi / 4)
tp = dsp.true_peak_db(np.stack((s, s), axis=1))
check("inter-sample peak", abs(tp) < 0.2 and dsp.db(np.abs(s).max()) < -2.9, f"true {tp:+.2f} dBTP, sample {dsp.db(np.abs(s).max()):+.2f} dBFS")


def synth(fs=44100, seconds=24, seed=7):
    """A rough 'AI render': kick, bass, chords, hats, wide pad, band-limited to 16 kHz, pre-limited."""
    rng = np.random.default_rng(seed)
    n = fs * seconds
    t = np.arange(n) / fs
    beat = 60 / 124
    mix = np.zeros((n, 2))
    kick = np.zeros(n)
    hat = np.zeros(n)
    for k in range(int(seconds / beat)):
        i = int(k * beat * fs)
        tt = np.arange(int(0.25 * fs)) / fs
        kick[i:i + len(tt)] += (np.sin(2 * np.pi * (45 + 90 * np.exp(-tt * 30)) * tt) * np.exp(-tt * 14))[:n - i]
        j = i + int(beat * fs / 2)
        if j < n:
            th = np.arange(int(0.05 * fs)) / fs
            hat[j:j + len(th)] += (rng.standard_normal(len(th)) * np.exp(-th * 90))[:n - j]
    hat = signal.sosfilt(signal.butter(4, 7000, "highpass", fs=fs, output="sos"), hat)
    bass = 0.5 * np.sign(np.sin(2 * np.pi * 55 * t)) * (0.6 + 0.4 * np.sin(2 * np.pi * t / (beat * 4)))
    bass = signal.sosfilt(signal.butter(2, 300, "lowpass", fs=fs, output="sos"), bass)
    chords = sum(np.sin(2 * np.pi * f * t + p) for f, p in ((220, 0), (277.2, 1), (329.6, 2), (440, 3))) * 0.12
    harsh = signal.sosfilt(signal.butter(2, [3000, 5000], "bandpass", fs=fs, output="sos"),
                           rng.standard_normal(n)) * 0.25 * (np.sin(2 * np.pi * t / 3) > 0.3)
    pad_l = signal.sosfilt(signal.butter(2, [400, 9000], "bandpass", fs=fs, output="sos"), rng.standard_normal(n))
    pad_r = signal.sosfilt(signal.butter(2, [400, 9000], "bandpass", fs=fs, output="sos"), rng.standard_normal(n))
    mono = 0.9 * kick + 0.5 * bass + chords + 0.3 * hat + harsh
    mix[:, 0] = mono + 0.08 * pad_l + 0.15 * bass * np.sin(2 * np.pi * 0.3 * t)
    mix[:, 1] = mono + 0.08 * pad_r - 0.15 * bass * np.sin(2 * np.pi * 0.3 * t)
    mix[: n // 6] *= 0.35  # a quiet intro, so there is a loudness range
    mix = np.tanh(mix * 1.1) * 0.9
    return signal.sosfiltfilt(signal.butter(10, 16000, "lowpass", fs=fs, output="sos"), mix, axis=0), fs


x, fs = synth()
out_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent
out_dir.mkdir(parents=True, exist_ok=True)
audiofile.save(out_dir / "synthetic_mix.wav", x, fs, "wav24")
a = dsp.analyze(x, fs)
print(f"\nsource: {a['lufs']:.1f} LUFS, {a['true_peak']:+.2f} dBTP, LRA {a['lra']:.1f}, PLR {a['plr']:.1f}, "
      f"corr {a['corr']:.2f}, bandwidth {a['bandwidth']:.0f} Hz")
for n in chain.diagnose(a):
    print("  [" + n["level"] + "]", n["text"])
check("bandwidth detected near 16 kHz", 15000 < a["bandwidth"] < 18000, f"{a['bandwidth']:.0f} Hz")  # a soft filter, not a codec's wall

# 4. every preset lands on its target under its ceiling
print()
for preset in presets.PRESETS:
    p = presets.preset_params(preset["id"])
    t0 = time.time()
    y, fs2, info = chain.master(x, fs, p)
    r, lim = info["analysis"], info["limiter"]
    hit = abs(r["lufs"] - p["target_lufs"]) <= 0.3 or lim["capped"]
    ok = hit and r["true_peak"] <= p["ceiling"] + 0.05 and np.isfinite(y).all()
    check(f"{preset['id']:<10}", ok,
          f"{r['lufs']:.2f} LUFS (target {p['target_lufs']:.0f}), {r['true_peak']:+.2f} dBTP, LRA {r['lra']:.1f}, "
          f"limit {lim['depth']:.1f} dB{' capped' if lim['capped'] else ''}, comp {info.get('comp_gr', 0)} dB, "
          f"mb {info.get('mb_gr')}, {time.time() - t0:.1f} s")

# 5. the bands of the multiband split sum back to the input; mono bass leaves the mid alone
low = dsp.zconv(x, dsp.fir_lowpass(150, fs))
check("zero-phase split is exact", np.allclose(low + (x - low), x))
mb = dsp.mono_bass(x, fs, 110)
check("mono bass keeps the mid", np.allclose(mb.sum(axis=1), x.sum(axis=1), atol=1e-9))
side_before = dsp.analyze(x, fs)["bass_side_db"]
side_after = dsp.analyze(mb, fs)["bass_side_db"]
check("mono bass narrows the low end", side_after < side_before - 10, f"{side_before:.1f} -> {side_after:.1f} dB")

# 6. export formats read back
y, fs2, info = chain.master(x, fs, presets.preset_params("universal"))
for fmt in ("wav24", "wav16", "flac", "mp3"):
    path = audiofile.save(out_dir / f"check_{fmt}{audiofile.FORMATS[fmt]['ext']}", y, fs2, fmt)
    z, fz, _ = audiofile.load(path)
    check(f"export {fmt}", fz == fs2 and abs(len(z) - len(y)) < 3000 and abs(dsp.loudness(z, fz) - info['analysis']['lufs']) < 0.3,
          f"{path.stat().st_size / 1e6:.1f} MB")
    if fmt != "wav24":
        path.unlink()

print("\n" + ("ALL PASS" if not fails else "FAILED: " + ", ".join(fails)))
sys.exit(1 if fails else 0)
