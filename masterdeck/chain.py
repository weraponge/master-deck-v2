"""The mastering chain: cleanup, tone, dynamics, colour, loudness."""
from __future__ import annotations

import copy

import numpy as np
from scipy import signal

from . import dsp, presets

AMOUNT_KEYS = ("deharsh", "shimmer", "autotone", "mb_low", "mb_mid", "mb_high", "saturation")
EQ_TYPES = ("lowshelf", "peak", "highshelf")


def _clamp(v, lo, hi):
    return max(lo, min(hi, float(v)))


def resolve(params: dict | None) -> dict:
    """Defaults + user values, validated, with the intensity macro folded in."""
    p = copy.deepcopy(presets.DEFAULTS)
    for k, v in (params or {}).items():
        if k in p:
            p[k] = v
    for k, (lo, hi) in presets.RANGES.items():
        p[k] = _clamp(p[k], lo, hi)
    for k in ("cleanup_on", "eq_on", "dyn_on", "color_on"):
        p[k] = bool(p[k])
    p["sample_rate"] = int(p["sample_rate"]) if int(p["sample_rate"]) in presets.SAMPLE_RATES else 0
    if p["tone_target"] != "reference" and p["tone_target"] not in presets.TARGET_NAMES:
        p["tone_target"] = "balanced"
    eq = []
    for band, base in zip(list(p["eq"])[:5], presets.DEFAULTS["eq"]):
        kind = band.get("type", base["type"])
        eq.append({
            "type": kind if kind in EQ_TYPES else base["type"],
            "f": _clamp(band.get("f", base["f"]), 20, 20000),
            "g": _clamp(band.get("g", 0.0), -12, 12),
            "q": _clamp(band.get("q", base["q"]), 0.3, 6),
        })
    p["eq"] = eq
    i = p["intensity"]
    for k in AMOUNT_KEYS:
        p[k] = _clamp(p[k] * i, 0, 1)
    p["comp_ratio"] = 1 + (p["comp_ratio"] - 1) * i
    p["width"] = _clamp(1 + (p["width"] - 1) * i, 0, 2)
    for band in p["eq"]:
        band["g"] = _clamp(band["g"] * i, -12, 12)
    return p


def master(x: np.ndarray, fs: int, params: dict | None = None, progress=None, reference=None, context=None):
    """Master a stereo float signal. Returns (audio, sample_rate, report).

    With context ({"level", "spectrum", "bandwidth"} of the whole track), x is a window of a
    longer track: a quick preview that is placed and toned as the full render would do it.
    """
    p = resolve(params)
    note = progress or (lambda *a: None)
    info: dict = {}
    note("Preparing", 0.03)
    if p["sample_rate"] and p["sample_rate"] != fs:
        x = dsp.resample(x, fs, p["sample_rate"])
        fs = p["sample_rate"]
    offset = 0.0
    if context is not None:
        level = float(context["level"])
        offset = max(dsp.loudness(x, fs), -70.0) - level  # how much louder this window is than the track
    else:
        level = dsp.loudness(x, fs)
        if level < -60:
            raise ValueError("This file is silent.")
    x = x * float(dsp.lin(-18.0 - level))  # working level: thresholds mean the same on every track
    x = x - x.mean(axis=0)

    if p["cleanup_on"]:
        note("Cleanup", 0.08)
        if p["hp_freq"] >= 10:
            x = signal.sosfilt(signal.butter(2, p["hp_freq"], "highpass", fs=fs, output="sos"), x, axis=0)
        if p["mono_bass_freq"] >= 20:
            x = dsp.mono_bass(x, fs, p["mono_bass_freq"])
        if p["deharsh"] > 0.01:
            x, info["deharsh_db"] = dsp.dynamic_band(x, fs, 2500, 7000, p["deharsh"], margin_db=1.5, max_cut=6.0)
        note("Cleanup", 0.2)
        if p["shimmer"] > 0.01:
            x, info["shimmer_db"] = dsp.dynamic_band(x, fs, 9000, 1e9, p["shimmer"], static_db=1.5,
                                                     margin_db=1.0, max_cut=8.0)

    if p["eq_on"]:
        note("Tone", 0.3)
        if p["autotone"] > 0.01:
            if context is not None:  # the whole track's balance, not this window's
                spec = {"db": np.asarray(context["spectrum"], dtype=float), "bandwidth": float(context["bandwidth"])}
            else:
                spec = dsp.ltas(x, fs)
            use_ref = p["tone_target"] == "reference" and reference is not None
            target = np.asarray(reference, dtype=float) if use_ref else presets.target_curve(p["tone_target"])
            curve = dsp.autotone_curve(spec["db"], target, p["autotone"], spec["bandwidth"])
            x = dsp.apply_curve(x, fs, curve)
            info["autotone"] = curve.round(2).tolist()
        sos = [dsp.biquad(b["type"], b["f"], b["g"], b["q"], fs) for b in p["eq"] if abs(b["g"]) > 0.05]
        if sos:
            x = signal.sosfilt(np.array(sos), x, axis=0)

    if p["dyn_on"]:
        note("Dynamics", 0.45)
        if p["comp_ratio"] > 1.01:
            x, gr = dsp.compress(x, fs, p["comp_threshold"], p["comp_ratio"], p["comp_attack"], p["comp_release"])
            info["comp_gr"] = round(float(np.percentile(gr, 99)), 2)
        note("Dynamics", 0.55)
        amounts = (p["mb_low"], p["mb_mid"], p["mb_high"])
        if max(amounts) > 0.01:
            x, info["mb_gr"] = dsp.multiband(x, fs, amounts)

    if p["color_on"]:
        note("Colour", 0.68)
        if p["saturation"] > 0.01:
            x = dsp.saturate(x, p["saturation"])
        if abs(p["width"] - 1) > 0.005:
            x = dsp.widen(x, p["width"])

    note("Loudness", 0.75)
    y, info["limiter"] = dsp.maximize(x, fs, p["target_lufs"] + offset, p["ceiling"], p["lim_release"],
                                      p["max_gr"], note)
    info["fs"] = fs
    info["target_lufs"] = p["target_lufs"]
    info["ceiling"] = p["ceiling"]
    if context is not None:
        info["preview"] = True
        info["est_lufs"] = round(dsp.loudness(y, fs) - offset, 2)
        return y, fs, info
    note("Measuring", 0.94)
    info["analysis"] = dsp.analyze(y, fs)
    info["notes"] = result_notes(info)
    return y, fs, info


def _band_mean(spec, lo, hi):
    m = (dsp.BANDS >= lo) & (dsp.BANDS <= hi)
    return float(np.asarray(spec)[m].mean())


def diagnose(a: dict) -> list[dict]:
    """Plain-language findings about a source file."""
    notes = []
    add = lambda level, text: notes.append({"level": level, "text": text})
    spec = np.asarray(a["spectrum"])
    target = presets.target_curve("balanced")
    mid = _band_mean(spec, 300, 2000)
    tmid = _band_mean(target, 300, 2000)

    if a["bandwidth"] < 17000:
        add("info", f"The top end stops near {a['bandwidth'] / 1000:.1f} kHz, typical of AI generators and lossy "
                    "files. Boosting above that would only add noise, so auto-tone leaves it alone.")
    if a["clipped"] > 20 or a["true_peak"] > 0.0:
        add("warn", f"Peaks reach {a['true_peak']:+.1f} dBTP with {a['clipped']:,} samples at full scale. "
                    "The limiter restores headroom, but clipping baked into the file cannot be undone.")
    if a["plr"] < 9.0:
        add("warn", f"Already dense: only {a['plr']:.1f} dB between peak and loudness. Pushing it louder costs "
                    "punch, so keep the target near -14 LUFS.")
    elif a["plr"] > 16.0:
        add("good", f"Wide dynamics ({a['plr']:.1f} dB peak to loudness): plenty of room to shape.")
    if a["corr"] < 0.15:
        add("warn", f"Very wide or phasey stereo (correlation {a['corr']:.2f}). Parts may thin out on mono "
                    "speakers; keep Mono bass on and avoid extra width.")
    elif a["corr"] > 0.97:
        add("info", "Almost mono. A little stereo width can open it up.")
    if a["bass_side_db"] > -12.0 and a["corr"] < 0.97:
        add("info", "The bass is spread wide below 120 Hz. Mono bass will focus it for clubs and phones.")
    harsh = (_band_mean(spec, 2500, 6000) - mid) - (_band_mean(target, 2500, 6000) - tmid)
    if harsh > 3.0:
        add("warn", f"Upper mids (2.5 to 6 kHz) run about {harsh:.0f} dB hot. Raise De-harsh if it sounds edgy.")
    air = (_band_mean(spec, 6000, 12000) - mid) - (_band_mean(target, 6000, 12000) - tmid)
    if air < -5.0:
        add("info", f"The top end is about {-air:.0f} dB darker than a typical master. Auto-tone will lift it.")
    bass = (_band_mean(spec, 50, 160) - mid) - (_band_mean(target, 50, 160) - tmid)
    if bass > 4.5:
        add("info", f"The low end is about {bass:.0f} dB heavier than a typical master. Auto-tone will trim it.")
    elif bass < -5.0:
        add("info", f"The low end is about {-bass:.0f} dB lighter than a typical master. Auto-tone will fill it.")
    if a["dc"] > 0.003:
        add("info", "A DC offset was found and is removed in cleanup.")
    if not notes:
        add("good", "No technical problems found: a clean source.")
    return notes


def result_notes(info: dict) -> list[dict]:
    """Findings about a finished master."""
    notes = []
    a, lim = info["analysis"], info["limiter"]
    miss = info["target_lufs"] - a["lufs"]
    if lim["capped"] and miss > 0.3:
        notes.append({"level": "warn", "text":
                      f"Stopped {miss:.1f} dB short of the target: reaching it needs more limiting than the guard "
                      f"allows ({lim['depth']:.1f} dB). Raise Limiting guard, add saturation, or accept the "
                      "quieter, cleaner master."})
    elif lim["max_gr"] < 0.3:
        notes.append({"level": "good", "text": "No limiting was needed: every transient is intact."})
    elif lim["depth"] <= 3.0:
        notes.append({"level": "good", "text":
                      f"Light limiting ({lim['depth']:.1f} dB on the loudest moments): transparent."})
    else:
        notes.append({"level": "info", "text":
                      f"Firm limiting ({lim['depth']:.1f} dB on the loudest moments). Compare with the original "
                      "at matched loudness and check the drums still punch."})
    if a["true_peak"] > info["ceiling"] + 0.05:
        notes.append({"level": "warn", "text": f"True peak is {a['true_peak']:+.2f} dBTP, above the ceiling."})
    return notes
