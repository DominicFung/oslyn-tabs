"""YAML config, device choice, and checkpoint paths."""

from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any

import torch
import yaml

DEFAULTS: dict[str, Any] = {
    "sample_rate": 16000,
    "hop_ms": 100,
    "n_fft": 2048,
    "n_mels": 64,
    "fmin": 60.0,
    "fmax": 7600.0,
    "hidden": 96,
    "chart_dim": 64,
    "chart_len": 64,
    "window_frames": 80,
    "windows_per_take": 16,
    "early_ms": 700,
    "late_ms": 250,
    "peak_early_ms": 150,
    "batch_size": 16,
    "epochs": 30,
    "lr": 1e-3,
    "weight_decay": 1e-4,
    "pos_weight": 8.0,
    "threshold": 0.5,
    "cooldown_ms": 2500,
    "match_window_ms": 5000,
    "device": "auto",
    "seed": 7,
    "workers": 0,
    "holdout_song": "",
    "holdout_fraction": 0.15,
    "min_taps": 1,
    "min_duration_s": 30,
    "checkpoint_dir": "checkpoints",
    "cache_dir": "data/cache",
    "augment": {
        "enabled": True,
        "noise_snr_db": [8, 28],
        "tempo": [0.92, 1.08],
        "pitch_semitones": [-2, 2],
        "gain_db": [-8, 6],
        "tilt_db": [-4, 4],
        "highpass_hz": [50, 140],
    },
}


def deep_update(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            deep_update(base[key], value)
        else:
            base[key] = value
    return base


def load_config(path: str | Path | None = None, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = copy.deepcopy(DEFAULTS)
    if path:
        with open(path, encoding="utf-8") as handle:
            loaded = yaml.safe_load(handle) or {}
        if not isinstance(loaded, dict):
            raise SystemExit(f"Config {path} must be a mapping.")
        deep_update(cfg, loaded)
    if overrides:
        deep_update(cfg, overrides)
    return cfg


def hop_samples(cfg: dict[str, Any]) -> int:
    hop = int(round(cfg["sample_rate"] * cfg["hop_ms"] / 1000))
    if hop < 1:
        raise SystemExit("hop_ms is too small for the sample rate.")
    return hop


def resolve_device(name: str) -> torch.device:
    choice = name
    mps = getattr(torch.backends, "mps", None)
    mps_ok = bool(mps is not None and mps.is_available())
    if name == "auto":
        if torch.cuda.is_available():
            choice = "cuda"
        elif mps_ok:
            choice = "mps"
        else:
            choice = "cpu"
    if choice == "mps" and not mps_ok:
        raise SystemExit("MPS was requested, but torch.backends.mps.is_available() is false.")
    if choice == "cuda" and not torch.cuda.is_available():
        raise SystemExit("CUDA was requested, but torch.cuda.is_available() is false.")
    return torch.device(choice)


def sagemaker_paths(data: str | None, checkpoint_dir: str | None) -> tuple[str | None, str | None]:
    """Prefer SageMaker channel env vars when the CLI left a path unset."""
    resolved_data = data or os.environ.get("SM_CHANNEL_TRAINING") or os.environ.get("SM_CHANNEL_TRAIN")
    resolved_ckpt = checkpoint_dir or os.environ.get("SM_MODEL_DIR")
    return resolved_data, resolved_ckpt


def output_dir() -> Path | None:
    raw = os.environ.get("SM_OUTPUT_DATA_DIR")
    return Path(raw) if raw else None
