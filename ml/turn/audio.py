"""Log-mel frames at the decision rate, and decoding take audio.

Frame ``i`` is the analysis window centered at ``i * hop_ms``. With the default
config that is 10 Hz. The filterbank is HTK mel (2595 log10), triangular,
unnormalized. Power is natural-logged as ``ln(mel + 1e-6)``. The ONNX graph
consumes these frames. The app has to reproduce this frontend; ``vocab.json``
written next to the ONNX file records the constants.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import numpy as np
import torch

from turn.config import hop_samples


def hz_to_mel(hz: np.ndarray | float) -> np.ndarray | float:
    return 2595.0 * np.log10(1.0 + np.asarray(hz, dtype=np.float64) / 700.0)


def mel_to_hz(mel: np.ndarray) -> np.ndarray:
    return 700.0 * (np.power(10.0, np.asarray(mel, dtype=np.float64) / 2595.0) - 1.0)


def mel_filterbank(sample_rate: int, n_fft: int, n_mels: int, fmin: float, fmax: float) -> np.ndarray:
    n_freqs = n_fft // 2 + 1
    mels = np.linspace(hz_to_mel(fmin), hz_to_mel(fmax), n_mels + 2)
    hz = mel_to_hz(mels)
    bins = np.floor((n_fft + 1) * hz / sample_rate).astype(int)
    bank = np.zeros((n_mels, n_freqs), dtype=np.float32)
    for index in range(n_mels):
        left, center, right = int(bins[index]), int(bins[index + 1]), int(bins[index + 2])
        if center <= left:
            center = left + 1
        if right <= center:
            right = center + 1
        for freq in range(left, center):
            if 0 <= freq < n_freqs:
                bank[index, freq] = (freq - left) / (center - left)
        for freq in range(center, right):
            if 0 <= freq < n_freqs:
                bank[index, freq] = (right - freq) / (right - center)
    return bank


_BANKS: dict[tuple[int, int, int, float, float], np.ndarray] = {}


def filterbank_for(cfg: dict[str, Any]) -> np.ndarray:
    key = (
        int(cfg["sample_rate"]),
        int(cfg["n_fft"]),
        int(cfg["n_mels"]),
        float(cfg["fmin"]),
        float(cfg["fmax"]),
    )
    bank = _BANKS.get(key)
    if bank is None:
        bank = mel_filterbank(*key)
        _BANKS[key] = bank
    return bank


def log_mel(wave: np.ndarray, cfg: dict[str, Any]) -> np.ndarray:
    """Return ``[frames, n_mels]`` float32. An empty wave yields one silent frame."""
    samples = np.asarray(wave, dtype=np.float32).reshape(-1)
    if samples.size == 0:
        return np.zeros((1, int(cfg["n_mels"])), dtype=np.float32)
    n_fft = int(cfg["n_fft"])
    hop = hop_samples(cfg)
    window = torch.hann_window(n_fft)
    tensor = torch.from_numpy(samples)
    spec = torch.stft(
        tensor,
        n_fft=n_fft,
        hop_length=hop,
        win_length=n_fft,
        window=window,
        center=True,
        return_complex=True,
    )
    power = spec.abs().clamp_min(1e-10).pow(2)
    bank = torch.from_numpy(filterbank_for(cfg))
    mel = bank @ power
    logged = torch.log(mel + 1e-6).transpose(0, 1).contiguous()
    return logged.numpy().astype(np.float32)


def resample_linear(wave: np.ndarray, target_len: int) -> np.ndarray:
    samples = np.asarray(wave, dtype=np.float32).reshape(-1)
    if target_len <= 0:
        return np.zeros(0, dtype=np.float32)
    if samples.size == target_len:
        return samples
    if samples.size == 0:
        return np.zeros(target_len, dtype=np.float32)
    if samples.size == 1:
        return np.full(target_len, samples[0], dtype=np.float32)
    source_x = np.linspace(0.0, 1.0, num=samples.size, endpoint=False)
    target_x = np.linspace(0.0, 1.0, num=target_len, endpoint=False)
    return np.interp(target_x, source_x, samples).astype(np.float32)


def _to_mono(wave: np.ndarray) -> np.ndarray:
    samples = np.asarray(wave, dtype=np.float32)
    if samples.ndim == 1:
        return samples
    if samples.shape[0] <= 8 and samples.shape[0] < samples.shape[-1]:
        return samples.mean(axis=0).astype(np.float32)
    return samples.mean(axis=-1).astype(np.float32)


def decode_wav(path: Path) -> tuple[np.ndarray, int]:
    import wave

    with wave.open(str(path), "rb") as handle:
        channels = handle.getnchannels()
        rate = handle.getframerate()
        width = handle.getsampwidth()
        frames = handle.readframes(handle.getnframes())
    if width == 2:
        data = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    elif width == 4:
        data = np.frombuffer(frames, dtype=np.int32).astype(np.float32) / 2147483648.0
    elif width == 1:
        data = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        raise RuntimeError(f"Unsupported wav width {width} in {path}")
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    return data.astype(np.float32), rate


def decode_with_ffmpeg(path: Path, sample_rate: int) -> np.ndarray:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError(
            f"Cannot decode {path.name}. Install ffmpeg (brew install ffmpeg) "
            "so webm/opus takes can be read."
        )
    proc = subprocess.run(
        [ffmpeg, "-v", "error", "-i", str(path), "-f", "f32le", "-ac", "1", "-ar", str(sample_rate), "pipe:1"],
        check=False,
        capture_output=True,
    )
    if proc.returncode != 0:
        message = proc.stderr.decode("utf-8", errors="replace").strip() or "ffmpeg failed"
        raise RuntimeError(f"Could not decode {path}: {message}")
    return np.frombuffer(proc.stdout, dtype=np.float32).copy()


def decode_audio(path: Path, sample_rate: int) -> np.ndarray:
    """Mono float32 at ``sample_rate``."""
    suffix = path.suffix.lower()
    if suffix == ".wav":
        wave, rate = decode_wav(path)
        if rate == sample_rate:
            return wave
        target = int(round(len(wave) * sample_rate / rate))
        return resample_linear(wave, target)
    if suffix in {".flac", ".ogg"}:
        try:
            import soundfile as sf

            data, rate = sf.read(str(path), always_2d=False)
            wave = _to_mono(np.asarray(data))
            if rate != sample_rate:
                wave = resample_linear(wave, int(round(len(wave) * sample_rate / rate)))
            return wave
        except Exception:
            return decode_with_ffmpeg(path, sample_rate)
    return decode_with_ffmpeg(path, sample_rate)


def align_audio(parts: list[tuple[np.ndarray, float]], sample_rate: int, duration_ms: float) -> np.ndarray:
    """Place each part at its start time. Later parts overwrite overlap."""
    total = int(round(duration_ms / 1000.0 * sample_rate))
    for wave, start_ms in parts:
        end = int(round(start_ms / 1000.0 * sample_rate)) + len(wave)
        total = max(total, end)
    out = np.zeros(max(total, 1), dtype=np.float32)
    for wave, start_ms in parts:
        start = int(round(start_ms / 1000.0 * sample_rate))
        if start >= len(out):
            continue
        count = min(len(wave), len(out) - start)
        if count > 0:
            out[start : start + count] = wave[:count]
    return out


def load_aligned_wave(take: dict[str, Any], cfg: dict[str, Any], cache_dir: Path | None) -> np.ndarray:
    sample_rate = int(cfg["sample_rate"])
    cached = take.get("wave")
    if cached is not None:
        wave = np.asarray(cached, dtype=np.float32).reshape(-1)
        origin = int(take.get("sr") or sample_rate)
        if origin != sample_rate:
            wave = resample_linear(wave, int(round(len(wave) * sample_rate / origin)))
        return wave
    slug = str(take.get("id", "take")).replace("/", "_")
    cache_path = None if cache_dir is None else Path(cache_dir) / f"{slug}.{sample_rate}.npy"
    if cache_path is not None and cache_path.is_file():
        return np.load(cache_path)
    parts: list[tuple[np.ndarray, float]] = []
    for item in take.get("audio") or []:
        path = Path(item["path"])
        if not path.is_file():
            raise FileNotFoundError(f"Missing audio for {take.get('id')}: {path}")
        decoded = decode_audio(path, sample_rate)
        parts.append((decoded, float(item.get("start_ms", 0))))
    if not parts:
        raise FileNotFoundError(f"Take {take.get('id')} has no audio.")
    wave = align_audio(parts, sample_rate, float(take.get("duration_ms") or 0))
    if cache_path is not None:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        np.save(cache_path, wave)
    return wave
