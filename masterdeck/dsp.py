"""Master Deck DSP: metering, filters and dynamics.

Audio is float64 with shape (n, 2). Everything is offline, so filters that would
smear phase run zero-phase and the limiter looks ahead for free.
"""
from __future__ import annotations

import numpy as np
from scipy import signal
from scipy.ndimage import minimum_filter1d, uniform_filter1d

EPS = 1e-12
HOP = 64  # control-rate block for envelopes (about 1.4 ms at 44.1 kHz)
BANDS = np.geomspace(20.0, 20000.0, 121)  # 1/12-octave display and matching grid


def db(x):
    return 20.0 * np.log10(np.maximum(x, EPS))


def lin(d):
    return 10.0 ** (np.asarray(d, dtype=np.float64) / 20.0)


# ---------------------------------------------------------------- loudness (ITU-R BS.1770-4)

def k_weight_sos(fs: float) -> np.ndarray:
    f0, g, q = 1681.974450955533, 3.999843853973347, 0.7071752369554196
    k = np.tan(np.pi * f0 / fs)
    vh = 10 ** (g / 20)
    vb = vh ** 0.4996667741545416
    a0 = 1 + k / q + k * k
    shelf = [(vh + vb * k / q + k * k) / a0, 2 * (k * k - vh) / a0, (vh - vb * k / q + k * k) / a0,
             1.0, 2 * (k * k - 1) / a0, (1 - k / q + k * k) / a0]
    f0, q = 38.13547087602444, 0.5003270373238773
    k = np.tan(np.pi * f0 / fs)
    a0 = 1 + k / q + k * k
    highpass = [1.0, -2.0, 1.0, 1.0, 2 * (k * k - 1) / a0, (1 - k / q + k * k) / a0]
    return np.array([shelf, highpass])


def k_power(x: np.ndarray, fs: float) -> np.ndarray:
    """Per-sample K-weighted power, summed over channels."""
    y = signal.sosfilt(k_weight_sos(fs), x, axis=0)
    return np.einsum("ij,ij->i", y, y)


def _block_means(c: np.ndarray, n: int, fs: float, win_s: float, hop_s: float) -> np.ndarray:
    w = int(round(win_s * fs))
    h = max(1, int(round(hop_s * fs)))
    if n < w:
        return np.array([c[-1] / max(n, 1)])
    starts = np.arange(0, n - w + 1, h)
    return (c[starts + w] - c[starts]) / w


def _lk(m):
    return -0.691 + 10.0 * np.log10(np.maximum(m, EPS))


def gated_loudness(p: np.ndarray, fs: float, detail: bool = False):
    """Integrated loudness (LUFS) from K-weighted power; with detail, range and timeline too."""
    n = len(p)
    c = np.concatenate(([0.0], np.cumsum(p)))
    m = _block_means(c, n, fs, 0.4, 0.1)
    lm = _lk(m)
    keep = lm > -70.0
    integrated = -70.0
    if keep.any():
        rel = _lk(m[keep].mean()) - 10.0
        g = m[keep & (lm > rel)]
        if g.size:
            integrated = float(_lk(g.mean()))
    if not detail:
        return integrated
    st = _block_means(c, n, fs, 3.0, 0.1)
    ls = _lk(st)
    ks = ls > -70.0
    lra = 0.0
    if ks.sum() > 1:
        rel = _lk(st[ks].mean()) - 20.0
        v = ls[ks & (ls > rel)]
        if v.size > 1:
            lra = float(np.percentile(v, 95) - np.percentile(v, 10))
    return {
        "lufs": integrated,
        "lra": lra,
        "short_max": float(ls.max()),
        "momentary_max": float(lm.max()),
        "timeline": np.maximum(ls[::5], -60.0).round(1).tolist(),
    }


def loudness(x: np.ndarray, fs: float, detail: bool = False):
    return gated_loudness(k_power(x, fs), fs, detail)


# ---------------------------------------------------------------- peaks

def oversampled_peak(x: np.ndarray, factor: int = 4, chunk: int = 1 << 18, pad: int = 64) -> np.ndarray:
    """Per-sample inter-sample peak estimate (linear), the larger of the two channels."""
    n = x.shape[0]
    out = np.zeros(n, dtype=np.float64)
    for ch in range(x.shape[1]):
        col = x[:, ch]
        for s in range(0, n, chunk):
            a, b = max(0, s - pad), min(n, s + chunk + pad)
            up = np.abs(signal.resample_poly(col[a:b], factor, 1)).reshape(-1, factor).max(axis=1)
            seg = up[s - a: s - a + min(chunk, n - s)]
            np.maximum(out[s:s + len(seg)], seg, out=out[s:s + len(seg)])
    return out


def true_peak_db(x: np.ndarray) -> float:
    return float(db(oversampled_peak(x).max()))


# ---------------------------------------------------------------- spectrum

def ltas(x: np.ndarray, fs: float) -> dict:
    """Long-term average spectrum on BANDS (1/3-octave smoothed PSD, dB) and the bandwidth."""
    n = x.shape[0]
    nper = 8192 if fs <= 50000 else 16384
    if n < nper:
        nper = max(256, 1 << int(np.log2(max(n, 256))))
    f, pxx = signal.welch(x, fs, nperseg=min(nper, n), noverlap=min(nper, n) // 2, axis=0)
    p = pxx.mean(axis=1)
    cs = np.concatenate(([0.0], np.cumsum(p)))
    lo = np.minimum(np.searchsorted(f, BANDS * 2 ** (-1 / 6)), len(p) - 1)
    hi = np.minimum(np.maximum(np.searchsorted(f, BANDS * 2 ** (1 / 6)), lo + 1), len(p))
    band = 10.0 * np.log10(np.maximum((cs[hi] - cs[lo]) / (hi - lo), 1e-20))
    band[BANDS >= fs / 2] = -200.0
    pdb = 10.0 * np.log10(p + 1e-30)
    mid = (f >= 1000) & (f <= 4000)
    ref = pdb[mid].mean() if mid.any() else pdb.max()
    above = np.nonzero(signal.medfilt(pdb, 9) > ref - 55.0)[0]
    bandwidth = float(f[above[-1]]) if above.size else fs / 2
    return {"db": band, "bandwidth": bandwidth, "f": f, "p": p}


def analyze(x: np.ndarray, fs: float) -> dict:
    """Everything the report and the UI show about a signal."""
    out = loudness(x, fs, detail=True)
    tp = true_peak_db(x)
    sp = float(db(np.abs(x).max()))
    rms = float(10 * np.log10(np.mean(x ** 2) + EPS))
    left, right = x[:, 0], x[:, 1]
    mid, side = (left + right) * 0.5, (left - right) * 0.5
    em, es = float(np.mean(mid ** 2)), float(np.mean(side ** 2))
    sl, sr = left.std(), right.std()
    corr = float(np.mean((left - left.mean()) * (right - right.mean())) / (sl * sr)) if sl > 1e-9 and sr > 1e-9 else 1.0
    spec = ltas(x, fs)
    nper = min(8192, len(mid))
    f, pm = signal.welch(mid, fs, nperseg=nper)
    _, ps = signal.welch(side, fs, nperseg=nper)
    low = f <= 120
    bass_side = float(10 * np.log10((ps[low].sum() + 1e-30) / (pm[low].sum() + 1e-30)))
    out.update({
        "true_peak": tp,
        "sample_peak": sp,
        "plr": tp - out["lufs"],
        "rms": rms,
        "crest": sp - rms,
        "corr": corr,
        "width_db": float(10 * np.log10((es + 1e-30) / (em + 1e-30))),
        "bass_side_db": bass_side,
        "dc": float(np.abs(x.mean(axis=0)).max()),
        "clipped": int((np.abs(x) >= 0.9995).sum()),
        "bandwidth": spec["bandwidth"],
        "spectrum": np.maximum(spec["db"], -200).round(2).tolist(),
    })
    return {k: (round(v, 3) if isinstance(v, float) else v) for k, v in out.items()}


# ---------------------------------------------------------------- filters

def biquad(kind: str, f: float, gain_db: float, q: float, fs: float) -> np.ndarray:
    """RBJ cookbook section (peak, lowshelf, highshelf) as one SOS row."""
    a_ = 10 ** (gain_db / 40)
    w = 2 * np.pi * min(f, fs * 0.45) / fs
    cs, sn = np.cos(w), np.sin(w)
    al = sn / (2 * q)
    if kind == "peak":
        b = [1 + al * a_, -2 * cs, 1 - al * a_]
        a = [1 + al / a_, -2 * cs, 1 - al / a_]
    else:
        sq = 2 * np.sqrt(a_) * al
        if kind == "lowshelf":
            b = [a_ * ((a_ + 1) - (a_ - 1) * cs + sq), 2 * a_ * ((a_ - 1) - (a_ + 1) * cs), a_ * ((a_ + 1) - (a_ - 1) * cs - sq)]
            a = [(a_ + 1) + (a_ - 1) * cs + sq, -2 * ((a_ - 1) + (a_ + 1) * cs), (a_ + 1) + (a_ - 1) * cs - sq]
        else:
            b = [a_ * ((a_ + 1) + (a_ - 1) * cs + sq), -2 * a_ * ((a_ - 1) + (a_ + 1) * cs), a_ * ((a_ + 1) + (a_ - 1) * cs - sq)]
            a = [(a_ + 1) - (a_ - 1) * cs + sq, 2 * ((a_ - 1) - (a_ + 1) * cs), (a_ + 1) - (a_ - 1) * cs - sq]
    return np.array([b[0] / a[0], b[1] / a[0], b[2] / a[0], 1.0, a[1] / a[0], a[2] / a[0]])


def zconv(x: np.ndarray, h: np.ndarray) -> np.ndarray:
    """Zero-phase FIR (odd, symmetric h) on every channel."""
    return signal.oaconvolve(x, h[:, None], mode="same", axes=0)


def fir_lowpass(fc: float, fs: float) -> np.ndarray:
    return signal.firwin(int(fs / 48000 * 2047) | 1, fc, fs=fs)


def apply_curve(x: np.ndarray, fs: float, curve_db: np.ndarray) -> np.ndarray:
    """Linear-phase EQ that follows a dB curve given on BANDS."""
    nyq = fs / 2
    keep = BANDS < nyq * 0.98
    c = curve_db[keep]
    f = np.concatenate(([0.0], BANDS[keep], [nyq]))
    g = lin(np.concatenate(([c[0]], c, [c[-1]])))
    return zconv(x, signal.firwin2(int(fs / 48000 * 4095) | 1, f, g, fs=fs))


def autotone_curve(spec_db: np.ndarray, target_db: np.ndarray, amount: float, bandwidth: float,
                   max_db: float = 6.0) -> np.ndarray:
    """Broad correction (dB on BANDS) that moves the track's balance toward a target."""
    f = BANDS
    ref = (f >= 200) & (f <= 4000)
    d = (target_db - target_db[ref].mean()) - (spec_db - spec_db[ref].mean())
    k = 17  # about 1.3 octaves: only broad strokes
    d = np.convolve(np.pad(d, k // 2, mode="edge"), np.ones(k) / k, "valid")
    d = np.clip(d, -max_db, max_db) * amount
    top = min(bandwidth * 0.85, 16000.0)
    d = np.where((f > top) & (d > 0), 0.0, d)      # never boost above what the source holds
    d = np.where((f < 35) & (d > 0), 0.0, d)       # never boost rumble
    d = np.where((f > 8000) & (d > 3.0), 3.0, d)   # air boosts stay modest
    fade = np.clip(np.minimum(np.log2(f / 20.0) / 0.6, np.log2(20000.0 / f) / 0.3), 0.0, 1.0)
    d = d * fade
    return np.convolve(np.pad(d, 2, mode="edge"), np.ones(5) / 5, "valid")


# ---------------------------------------------------------------- envelopes

def block_power(x: np.ndarray, hop: int = HOP) -> np.ndarray:
    n = (len(x) // hop) * hop
    if n == 0:
        return np.array([float(np.mean(x ** 2))])
    return (x[:n] ** 2).reshape(-1, hop, x.shape[1]).mean(axis=1).max(axis=1)


def _one_pole(v: np.ndarray, ms: float, fs: float, hop: int = HOP) -> np.ndarray:
    a = np.exp(-hop / (fs * ms / 1000.0))
    return signal.lfilter([1 - a], [1, -a], v)


def ar_smooth(target: np.ndarray, att_ms: float, rel_ms: float, fs: float, hop: int = HOP) -> np.ndarray:
    """Attack/release smoothing of a gain-reduction curve (dB, positive) at control rate."""
    ca = float(np.exp(-hop / (fs * max(att_ms, 0.05) / 1000.0)))
    cr = float(np.exp(-hop / (fs * max(rel_ms, 0.05) / 1000.0)))
    out, s = [], 0.0
    for v in target.tolist():
        c = ca if v > s else cr
        s = c * s + (1.0 - c) * v
        out.append(s)
    return np.asarray(out)


def to_audio_rate(blocks: np.ndarray, n: int, hop: int = HOP) -> np.ndarray:
    return np.interp(np.arange(n), np.arange(len(blocks)) * hop + hop / 2, blocks)


def gain_computer(level_db: np.ndarray, thr: float, ratio: float, knee: float = 6.0) -> np.ndarray:
    over = level_db - thr
    slope = 1.0 - 1.0 / ratio
    return np.where(over <= -knee / 2, 0.0,
                    np.where(over >= knee / 2, slope * over, slope * (over + knee / 2) ** 2 / (2 * knee)))


# ---------------------------------------------------------------- processors

def compress(x, fs, thr, ratio, att_ms, rel_ms, knee=6.0):
    """Stereo-linked RMS compressor. Returns audio and the reduction curve (dB, control rate)."""
    lvl = 10 * np.log10(np.maximum(_one_pole(block_power(x), 10.0, fs), EPS))
    gr = ar_smooth(gain_computer(lvl, thr, ratio, knee), att_ms, rel_ms, fs)
    return x * lin(-to_audio_rate(gr, len(x)))[:, None], gr


def multiband(x, fs, amounts, xo=(150.0, 4000.0)):
    """Three bands split zero-phase (they sum back exactly); each levels its own loudest parts."""
    low = zconv(x, fir_lowpass(xo[0], fs))
    lowmid = zconv(x, fir_lowpass(xo[1], fs))
    bands = (low, lowmid - low, x - lowmid)
    times = ((30.0, 220.0), (15.0, 140.0), (5.0, 90.0))
    out = np.zeros_like(x)
    reductions = []
    for band, amt, (att, rel) in zip(bands, amounts, times):
        if amt <= 0.01:
            out += band
            reductions.append(0.0)
            continue
        lvl = 10 * np.log10(np.maximum(_one_pole(block_power(band), 10.0, fs), EPS))
        active = lvl[lvl > lvl.max() - 40.0]
        thr = float(np.percentile(active, 75)) - 1.0
        y, gr = compress(band, fs, thr, 1.0 + 2.0 * amt, att, rel)
        avg = float(gr[gr > 0.05].mean()) if (gr > 0.05).any() else 0.0
        out += y * lin(0.7 * avg)
        reductions.append(round(float(np.percentile(gr, 99)), 2))
    return out, reductions


def dynamic_band(x, fs, f_lo, f_hi, amount, static_db=0.0, margin_db=2.0, max_cut=6.0):
    """Turn a band down only while it is hotter than its own norm (de-harsh, shimmer tame)."""
    nyq = fs / 2
    if f_lo >= nyq * 0.9:
        return x, 0.0
    if f_hi >= nyq * 0.95:
        sos = signal.butter(2, f_lo, "highpass", fs=fs, output="sos")
    else:
        sos = signal.butter(2, [f_lo, f_hi], "bandpass", fs=fs, output="sos")
    band = signal.sosfiltfilt(sos, x, axis=0)
    pb = _one_pole(block_power(band), 8.0, fs)
    pf = _one_pole(block_power(x), 30.0, fs)
    ratio = 10 * np.log10(np.maximum(pb, EPS) / np.maximum(pf, EPS))
    active = pf > pf.max() * 1e-4
    if not active.any():
        return x, 0.0
    over = np.clip(ratio - (float(np.median(ratio[active])) + margin_db), 0.0, None)
    cut = ar_smooth(np.minimum(over * 0.8, max_cut) * amount * active, 2.0, 60.0, fs) + static_db * amount
    g = to_audio_rate(cut, len(x))
    return x - band * (1.0 - lin(-g))[:, None], round(float(cut.max()), 2)


def mono_bass(x, fs, fc):
    mid, side = (x[:, 0] + x[:, 1]) * 0.5, (x[:, 0] - x[:, 1]) * 0.5
    side = signal.sosfiltfilt(signal.butter(2, fc, "highpass", fs=fs, output="sos"), side)
    return np.stack((mid + side, mid - side), axis=1)


def widen(x, width):
    mid, side = (x[:, 0] + x[:, 1]) * 0.5, (x[:, 0] - x[:, 1]) * 0.5 * width
    return np.stack((mid + side, mid - side), axis=1)


def saturate(x, amount):
    """Soft tanh saturation at 2x oversampling: adds density, rounds the tallest peaks."""
    k = 0.3 + 1.2 * amount
    ref = float(np.percentile(np.abs(x[::7]), 99.9)) or 1.0
    up = signal.resample_poly(x, 2, 1, axis=0)
    y = np.tanh(up * (k / ref)) * (ref / np.tanh(k))
    return signal.resample_poly(y, 1, 2, axis=0)[:len(x)]


def resample(x, fs, new_fs):
    from fractions import Fraction
    fr = Fraction(int(new_fs), int(fs))
    return signal.resample_poly(x, fr.numerator, fr.denominator, axis=0)


# ---------------------------------------------------------------- limiter and loudness target

def limiter_gain(pk_db, gain_db, ceiling_db, fs, lookahead_ms=4.0, release_ms=120.0):
    """Gain curve (dB, <= 0) that holds true peaks under the ceiling after gain_db is applied.

    Minimum filter, then a release that recovers 10 dB per release_ms, then a moving average
    of the same span: the average of values that are each <= the need is <= the need.
    """
    need = np.minimum(0.0, ceiling_db - (pk_db + gain_db))
    span = max(3, int(fs * lookahead_ms / 1000.0)) | 1
    m = minimum_filter1d(need, size=span, mode="nearest")
    ramp = np.arange(len(m)) * (10.0 / (release_ms / 1000.0 * fs))
    r = np.minimum.accumulate(m - ramp) + ramp
    return uniform_filter1d(r, size=span, mode="nearest")


def maximize(x, fs, target_lufs, ceiling_db, release_ms=120.0, max_gr=6.0, note=None):
    """Bring x to the target loudness under a true-peak ceiling. Returns audio and a report."""
    note = note or (lambda *a: None)
    pk_db = db(oversampled_peak(x))
    kp = k_power(x, fs)
    note("Loudness", 0.82)
    gain = target_lufs - gated_loudness(kp, fs)
    capped = False

    def solve(gain):
        g = limiter_gain(pk_db, gain, ceiling_db, fs, release_ms=release_ms)
        return g, max(0.0, float(-np.percentile(g[::16], 0.5)))

    for _ in range(6):
        g, depth = solve(gain)
        if depth > max_gr + 0.05:
            gain -= depth - max_gr
            capped = True
            g, depth = solve(gain)
        # the gain moves slowly next to the K filter, so K(x*g) is close to K(x)*g: exact below
        est = gated_loudness(kp * lin(gain + g) ** 2, fs)
        if capped or abs(target_lufs - est) <= 0.05:
            break
        gain += target_lufs - est
    y = x * lin(gain + g)[:, None]
    if not capped:
        err = target_lufs - loudness(y, fs)
        if abs(err) > 0.1:
            gain += err
            g, depth = solve(gain)
            if depth > max_gr + 0.05:
                gain -= depth - max_gr
                capped = True
                g, depth = solve(gain)
            y = x * lin(gain + g)[:, None]
    note("Loudness", 0.9)
    over = true_peak_db(y) - ceiling_db
    if over > 0.01:
        y *= float(lin(-over))
    return y, {
        "gain_db": round(float(gain), 2),
        "max_gr": round(float(-g.min()), 2),
        "depth": round(depth, 2),
        "capped": capped,
        "limiting_share": round(float((g[::16] < -0.1).mean()), 4),
    }
