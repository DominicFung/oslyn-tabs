"""A short audible preview of the training augmentation.

The random draws follow ``turn.augment.augment`` in the same order, with the
same config ranges, so a seed here is the augmentation the trainer would
apply to this slice.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from turn.augment import (
    apply_gain,
    apply_tempo,
    colored_noise,
    highpass,
    mix_noise,
    pitch_shift_wave,
    tilt_eq,
)
from turn.chords import transpose_chart


def augmentation_preview(
    wave: np.ndarray,
    events: list[dict[str, Any]],
    chords: list[dict[str, Any]],
    key: str,
    cfg: dict[str, Any],
    seed: int,
    sample_rate: int,
    seconds: float = 8.0,
) -> dict[str, Any]:
    limit = max(1, int(sample_rate * seconds))
    clip = np.asarray(wave, dtype=np.float32).reshape(-1)[:limit]
    window_ms = len(clip) / float(sample_rate) * 1000.0
    kept = [dict(event) for event in events if float(event.get("t", 0)) <= window_ms]
    rng = np.random.default_rng(int(seed))
    options = cfg.get("augment") or {}
    tempo_lo, tempo_hi = options.get("tempo", [1.0, 1.0])
    rate = float(rng.uniform(float(tempo_lo), float(tempo_hi)))
    clip, kept = apply_tempo(clip, kept, rate)
    pitch_lo, pitch_hi = options.get("pitch_semitones", [0, 0])
    semitones = int(rng.integers(int(pitch_lo), int(pitch_hi) + 1))
    clip = pitch_shift_wave(clip, semitones)
    chords, key = transpose_chart(chords, key, semitones)
    tilt_lo, tilt_hi = options.get("tilt_db", [0, 0])
    tilt = float(rng.uniform(float(tilt_lo), float(tilt_hi)))
    clip = tilt_eq(clip, sample_rate, tilt)
    hp_lo, hp_hi = options.get("highpass_hz", [0, 0])
    cutoff = float(rng.uniform(float(hp_lo), float(hp_hi)))
    clip = highpass(clip, sample_rate, cutoff)
    gain_lo, gain_hi = options.get("gain_db", [0, 0])
    gain = float(rng.uniform(float(gain_lo), float(gain_hi)))
    clip = apply_gain(clip, gain)
    snr_lo, snr_hi = options.get("noise_snr_db", [40, 40])
    kind = "pink" if rng.random() < 0.5 else "white"
    snr = float(rng.uniform(float(snr_lo), float(snr_hi)))
    clip = mix_noise(clip, colored_noise(len(clip), rng, kind), snr)
    peak = float(np.max(np.abs(clip))) if len(clip) else 0.0
    if peak > 1.0:
        clip = clip / peak
    return {
        "wave": clip.astype(np.float32),
        "events": kept,
        "chords": chords,
        "key": key,
        "knobs": {
            "tempo": round(rate, 3),
            "semitones": semitones,
            "tiltDb": round(tilt, 2),
            "highpassHz": round(cutoff, 1),
            "gainDb": round(gain, 2),
            "noise": kind,
            "snrDb": round(snr, 2),
            "seed": int(seed),
        },
    }
