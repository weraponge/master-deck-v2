"""Presets, tonal targets and streaming platform reference levels."""
from __future__ import annotations

import copy

import numpy as np

from .dsp import BANDS

VERSION = "1.0.0"


def _eq(low=0.0, mud=0.0, mid=0.0, presence=0.0, air=0.0):
    return [
        {"type": "lowshelf", "f": 80.0, "g": low, "q": 0.7},
        {"type": "peak", "f": 250.0, "g": mud, "q": 1.0},
        {"type": "peak", "f": 1000.0, "g": mid, "q": 1.0},
        {"type": "peak", "f": 3500.0, "g": presence, "q": 1.0},
        {"type": "highshelf", "f": 11000.0, "g": air, "q": 0.7},
    ]


DEFAULTS = {
    "cleanup_on": True, "hp_freq": 25.0, "mono_bass_freq": 110.0, "deharsh": 0.3, "shimmer": 0.3,
    "eq_on": True, "autotone": 0.5, "tone_target": "balanced", "eq": _eq(),
    "dyn_on": True, "comp_threshold": -20.0, "comp_ratio": 1.6, "comp_attack": 30.0, "comp_release": 200.0,
    "mb_low": 0.3, "mb_mid": 0.2, "mb_high": 0.3,
    "color_on": True, "saturation": 0.15, "width": 1.0,
    "target_lufs": -14.0, "ceiling": -1.0, "lim_release": 120.0, "max_gr": 6.0,
    "intensity": 1.0, "sample_rate": 0,
}

RANGES = {
    "hp_freq": (0, 60), "mono_bass_freq": (0, 250), "deharsh": (0, 1), "shimmer": (0, 1),
    "autotone": (0, 1), "comp_threshold": (-36, -6), "comp_ratio": (1, 4), "comp_attack": (1, 100),
    "comp_release": (40, 600), "mb_low": (0, 1), "mb_mid": (0, 1), "mb_high": (0, 1),
    "saturation": (0, 1), "width": (0, 1.6), "target_lufs": (-24, -6), "ceiling": (-3, -0.1),
    "lim_release": (30, 500), "max_gr": (1, 12), "intensity": (0, 1.5),
}

SAMPLE_RATES = (0, 44100, 48000, 88200, 96000)

# Long-term spectrum targets: PSD in dB relative to 1 kHz, as mastered music tends to sit.
_F = np.array([20, 30, 60, 100, 200, 500, 1000, 2000, 4000, 8000, 12000, 16000, 20000.0])
_BASE = np.array([6, 11, 14, 13, 9, 4, 0, -4, -8, -13, -17, -22, -30.0])
_TILT = {
    "balanced": [0] * 13,
    "bright": [0, 0, 0, 0, 0, 0, 0, 0.5, 1, 2, 2.5, 2.5, 2],
    "bass": [2, 3, 3, 2, 0.5, 0, 0, 0, 0.5, 1, 1.5, 1.5, 1],
    "warm": [0, 1, 1.5, 1.5, 1, 0.5, 0, -0.5, -1, -1.5, -2, -2.5, -3],
    "natural": [-3, -3, -2.5, -1.5, -0.5, 0, 0, 0, -0.5, -1, -1.5, -2, -2],
    "rock": [-2, -2, -1.5, -0.5, 0, 0, 0, 1, 1.5, 1, 0.5, 0, 0],
    "lofi": [0, 1, 1, 1, 1.5, 1, 0, -1, -2.5, -5, -7, -9, -10],
}
TARGET_NAMES = {
    "balanced": "Balanced", "bright": "Bright", "bass": "Bass-forward", "warm": "Warm",
    "natural": "Natural", "rock": "Mid-forward", "lofi": "Soft top",
}


def target_curve(name: str) -> np.ndarray:
    tilt = np.array(_TILT.get(name, _TILT["balanced"]), dtype=float)
    return np.interp(np.log2(BANDS), np.log2(_F), _BASE + tilt)


PRESETS = [
    {"id": "universal", "name": "Streaming Universal", "tag": "Balanced, safe everywhere", "params": {}},
    {"id": "aifix", "name": "AI Track Repair", "tag": "Suno and Udio: tame fizz, firm up the low end",
     "params": {"deharsh": 0.55, "shimmer": 0.7, "mono_bass_freq": 130.0, "autotone": 0.7, "width": 1.08,
                "saturation": 0.18, "mb_high": 0.4}},
    {"id": "pop", "name": "Pop", "tag": "Bright, forward, polished",
     "params": {"tone_target": "bright", "autotone": 0.6, "eq": _eq(mud=-1.0, air=1.0), "comp_ratio": 1.8,
                "mb_low": 0.3, "mb_mid": 0.25, "mb_high": 0.35, "saturation": 0.2, "width": 1.08,
                "target_lufs": -12.0}},
    {"id": "hiphop", "name": "Hip-Hop / Trap", "tag": "Deep sub, hard-hitting",
     "params": {"tone_target": "bass", "autotone": 0.6, "eq": _eq(low=1.5, mud=-1.0), "mono_bass_freq": 120.0,
                "comp_ratio": 1.8, "comp_attack": 40.0, "mb_low": 0.5, "mb_mid": 0.2, "mb_high": 0.3,
                "saturation": 0.25, "target_lufs": -11.0}},
    {"id": "edm", "name": "EDM / Dance", "tag": "Loud, wide, energetic",
     "params": {"tone_target": "bass", "autotone": 0.6, "eq": _eq(low=1.0, air=1.0), "mono_bass_freq": 130.0,
                "comp_ratio": 2.0, "mb_low": 0.5, "mb_mid": 0.3, "mb_high": 0.4, "saturation": 0.3,
                "width": 1.12, "target_lufs": -10.0}},
    {"id": "rock", "name": "Rock / Metal", "tag": "Punchy mids, tight low end",
     "params": {"tone_target": "rock", "autotone": 0.55, "eq": _eq(mud=-1.0, presence=1.0), "comp_ratio": 1.8,
                "comp_attack": 20.0, "mb_low": 0.35, "mb_mid": 0.3, "mb_high": 0.25, "saturation": 0.25,
                "target_lufs": -11.0}},
    {"id": "rnb", "name": "R&B / Soul", "tag": "Warm, smooth, full",
     "params": {"tone_target": "warm", "autotone": 0.55, "eq": _eq(low=1.0), "shimmer": 0.4,
                "comp_ratio": 1.6, "mb_low": 0.35, "saturation": 0.2, "target_lufs": -12.0}},
    {"id": "lofi", "name": "Lo-fi / Chill", "tag": "Soft top, tape warmth",
     "params": {"tone_target": "lofi", "autotone": 0.6, "shimmer": 0.6, "saturation": 0.4, "comp_ratio": 1.7,
                "mb_high": 0.2, "width": 0.95}},
    {"id": "acoustic", "name": "Acoustic / Folk", "tag": "Natural, gentle, open",
     "params": {"tone_target": "natural", "autotone": 0.4, "deharsh": 0.2, "shimmer": 0.2, "comp_ratio": 1.3,
                "mb_low": 0.15, "mb_mid": 0.15, "mb_high": 0.15, "saturation": 0.05, "target_lufs": -15.0}},
    {"id": "cinematic", "name": "Cinematic", "tag": "Wide dynamics, big space",
     "params": {"tone_target": "natural", "autotone": 0.35, "deharsh": 0.2, "shimmer": 0.2, "comp_ratio": 1.0,
                "mb_low": 0.1, "mb_mid": 0.1, "mb_high": 0.1, "saturation": 0.0, "width": 1.05,
                "target_lufs": -16.0, "lim_release": 200.0, "max_gr": 4.0}},
    {"id": "audiophile", "name": "Audiophile", "tag": "Minimal touch, full dynamics",
     "params": {"tone_target": "natural", "autotone": 0.25, "deharsh": 0.15, "shimmer": 0.15, "comp_ratio": 1.0,
                "mb_low": 0.0, "mb_mid": 0.0, "mb_high": 0.0, "saturation": 0.0, "target_lufs": -16.0,
                "lim_release": 200.0, "max_gr": 3.0}},
    {"id": "loud", "name": "Club / Loud", "tag": "Maximum level, still clean",
     "params": {"tone_target": "bass", "autotone": 0.5, "comp_ratio": 2.2, "mb_low": 0.55, "mb_mid": 0.35,
                "mb_high": 0.4, "saturation": 0.35, "target_lufs": -8.0, "lim_release": 90.0, "max_gr": 8.0}},
]

# Playback normalisation reference levels. Services publish or have been measured at these
# values and change them now and then: treat them as a guide.
PLATFORMS = [
    {"id": "spotify", "name": "Spotify", "lufs": -14.0, "up": True},
    {"id": "apple", "name": "Apple Music", "lufs": -16.0, "up": True},
    {"id": "youtube", "name": "YouTube", "lufs": -14.0, "up": False},
    {"id": "amazon", "name": "Amazon Music", "lufs": -14.0, "up": False},
    {"id": "tidal", "name": "Tidal", "lufs": -14.0, "up": False},
    {"id": "deezer", "name": "Deezer", "lufs": -15.0, "up": False},
    {"id": "soundcloud", "name": "SoundCloud", "lufs": -14.0, "up": False},
]


def preset_params(preset_id: str) -> dict:
    p = copy.deepcopy(DEFAULTS)
    for preset in PRESETS:
        if preset["id"] == preset_id:
            p.update(copy.deepcopy(preset["params"]))
            return p
    raise KeyError(f"Unknown preset: {preset_id}")
