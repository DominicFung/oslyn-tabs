"""Waveform augmentation.

Pitch shift moves the audio and the chart by the same number of semitones,
then degrees are measured from the shifted key, so the token sequence stays
put. Tempo stretch moves the taps with the audio. Noise, gain, tilt, and a
high-pass stand in for room noise, level, and mic coloration.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from turn.audio import resample_linear
from turn.chords import transpose_chart


def pitch_shift_wave(wave: np.ndarray, semitones: int) -> np.ndarray:
    if semitones == 0 or len(wave) == 0:
        return np.asarray(wave, dtype=np.float32)
    factor = 2.0 ** (semitones / 12.0)
    shorter = resample_linear(wave, max(1, int(round(len(wave) / factor))))
    return resample_linear(shorter, len(wave))


def apply_tempo(
    wave: np.ndarray,
    events: list[dict[str, Any]],
    rate: float,
) -> tuple[np.ndarray, list[dict[str, Any]]]:
    """``rate`` > 1 plays faster: the wave gets shorter and taps move earlier."""
    if rate <= 0:
        raise ValueError("tempo rate must be positive")
    target = max(1, int(round(len(wave) / rate)))
    stretched = resample_linear(wave, target)
    scaled = []
    for event in events:
        copy = dict(event)
        copy["t"] = float(event.get("t", 0)) / rate
        scaled.append(copy)
    return stretched, scaled


def highpass(wave: np.ndarray, sample_rate: int, cutoff_hz: float) -> np.ndarray:
    if cutoff_hz <= 0 or len(wave) == 0:
        return np.asarray(wave, dtype=np.float32)
    spec = np.fft.rfft(wave)
    freqs = np.fft.rfftfreq(len(wave), d=1.0 / sample_rate)
    gain = freqs / np.sqrt(freqs * freqs + cutoff_hz * cutoff_hz)
    filtered = np.fft.irfft(spec * gain, n=len(wave))
    return filtered.astype(np.float32)


def tilt_eq(wave: np.ndarray, sample_rate: int, tilt_db: float) -> np.ndarray:
    if abs(tilt_db) < 1e-3 or len(wave) == 0:
        return np.asarray(wave, dtype=np.float32)
    spec = np.fft.rfft(wave)
    freqs = np.fft.rfftfreq(len(wave), d=1.0 / sample_rate)
    ratio = np.log2(np.maximum(freqs, 1.0) / 1000.0)
    gain = np.power(10.0, tilt_db * ratio / 20.0)
    gain[0] = 1.0
    filtered = np.fft.irfft(spec * gain.astype(np.float64), n=len(wave))
    return filtered.astype(np.float32)


def colored_noise(n: int, rng: np.random.Generator, kind: str) -> np.ndarray:
    white = rng.normal(0.0, 1.0, n).astype(np.float32)
    if kind == "white" or n < 8:
        return white
    spec = np.fft.rfft(white)
    freqs = np.arange(spec.shape[0], dtype=np.float64)
    freqs[0] = 1.0
    spec = spec / np.sqrt(freqs)
    pink = np.fft.irfft(spec, n=n).astype(np.float32)
    scale = np.sqrt(np.mean(pink * pink) + 1e-8)
    return pink / scale


def mix_noise(wave: np.ndarray, noise: np.ndarray, snr_db: float) -> np.ndarray:
    signal = float(np.sqrt(np.mean(wave * wave) + 1e-8))
    target = signal / (10.0 ** (snr_db / 20.0))
    return (wave + noise * target).astype(np.float32)


def apply_gain(wave: np.ndarray, gain_db: float) -> np.ndarray:
    scaled = wave * (10.0 ** (gain_db / 20.0))
    peak = float(np.max(np.abs(scaled))) if len(scaled) else 0.0
    if peak > 1.0:
        scaled = scaled / peak
    return scaled.astype(np.float32)


def augment(
    wave: np.ndarray,
    events: list[dict[str, Any]],
    chords: list[dict[str, Any]],
    key: str,
    cfg: dict[str, Any],
    rng: np.random.Generator,
    sample_rate: int,
) -> tuple[np.ndarray, list[dict[str, Any]], list[dict[str, Any]], str]:
    options = cfg.get("augment") or {}
    tempo_lo, tempo_hi = options.get("tempo", [1.0, 1.0])
    rate = float(rng.uniform(float(tempo_lo), float(tempo_hi)))
    wave, events = apply_tempo(wave, events, rate)
    pitch_lo, pitch_hi = options.get("pitch_semitones", [0, 0])
    semitones = int(rng.integers(int(pitch_lo), int(pitch_hi) + 1))
    wave = pitch_shift_wave(wave, semitones)
    chords, key = transpose_chart(chords, key, semitones)
    tilt_lo, tilt_hi = options.get("tilt_db", [0, 0])
    wave = tilt_eq(wave, sample_rate, float(rng.uniform(float(tilt_lo), float(tilt_hi))))
    hp_lo, hp_hi = options.get("highpass_hz", [0, 0])
    cutoff = float(rng.uniform(float(hp_lo), float(hp_hi)))
    wave = highpass(wave, sample_rate, cutoff)
    gain_lo, gain_hi = options.get("gain_db", [0, 0])
    wave = apply_gain(wave, float(rng.uniform(float(gain_lo), float(gain_hi))))
    snr_lo, snr_hi = options.get("noise_snr_db", [40, 40])
    kind = "pink" if rng.random() < 0.5 else "white"
    noise = colored_noise(len(wave), rng, kind)
    wave = mix_noise(wave, noise, float(rng.uniform(float(snr_lo), float(snr_hi))))
    peak = float(np.max(np.abs(wave))) if len(wave) else 0.0
    if peak > 1.0:
        wave = wave / peak
    return wave.astype(np.float32), events, chords, key
