"""Training windows, the song holdout split, and synthetic takes."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import torch
from torch.utils.data import Dataset

from turn.audio import load_aligned_wave, log_mel
from turn.augment import augment
from turn.chords import encode_page_context
from turn.labels import soft_labels
from turn.manifest import expected_times_ms, frame_pages


def split_takes(
    takes: list[dict[str, Any]],
    holdout_song: str = "",
    fraction: float = 0.15,
    seed: int = 0,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Hold out one song, or enough whole songs to cover ``fraction`` of takes.

    A single song falls back to holding out a fraction of its takes, because
    there is no second song to keep out of training.
    """
    if not takes:
        return [], []
    if holdout_song:
        train = [take for take in takes if take.get("song_id") != holdout_song]
        test = [take for take in takes if take.get("song_id") == holdout_song]
        return train, test
    songs = sorted({str(take.get("song_id")) for take in takes})
    if len(songs) < 2:
        rng = np.random.default_rng(seed)
        order = list(takes)
        rng.shuffle(order)
        count = int(round(len(order) * fraction))
        if len(order) > 1:
            count = min(max(count, 1), len(order) - 1)
        else:
            count = 0
        test_ids = {take["id"] for take in order[:count]}
        test = [take for take in takes if take["id"] in test_ids]
        train = [take for take in takes if take["id"] not in test_ids]
        return train, test
    rng = np.random.default_rng(seed)
    shuffled = list(songs)
    rng.shuffle(shuffled)
    held: set[str] = set()
    held_count = 0
    total = len(takes)
    for song in shuffled[:-1]:
        song_count = sum(1 for take in takes if take.get("song_id") == song)
        if held and held_count / total >= fraction:
            break
        held.add(song)
        held_count += song_count
        if held_count / total >= fraction:
            break
    test = [take for take in takes if take.get("song_id") in held]
    train = [take for take in takes if take.get("song_id") not in held]
    return train, test


def _copy_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [dict(event) for event in events]


def _copy_chords(chords: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [dict(chord) for chord in chords]


def prepare_take(
    take: dict[str, Any],
    cfg: dict[str, Any],
    rng: np.random.Generator | None = None,
    train: bool = False,
    cache_dir: Path | None = None,
) -> dict[str, Any] | None:
    """Aligned log-mel, soft labels, and the page at each frame."""
    try:
        wave = load_aligned_wave(take, cfg, cache_dir)
    except FileNotFoundError:
        return None
    events = _copy_events(take.get("events") or [])
    chords = _copy_chords(take.get("chords") or [])
    key = str(take.get("key") or "C")
    augment_on = train and bool((cfg.get("augment") or {}).get("enabled", True))
    if augment_on:
        if rng is None:
            rng = np.random.default_rng()
        wave, events, chords, key = augment(wave, events, chords, key, cfg, rng, int(cfg["sample_rate"]))
    mel = log_mel(wave, cfg)
    hop_ms = float(cfg["hop_ms"])
    taps = expected_times_ms(events)
    labels = soft_labels(
        taps,
        mel.shape[0],
        hop_ms,
        float(cfg["early_ms"]),
        float(cfg["late_ms"]),
        float(cfg["peak_early_ms"]),
    )
    pages = frame_pages(events, mel.shape[0], hop_ms)
    return {"mel": mel, "labels": labels, "pages": pages, "chords": chords, "key": key, "events": events}


def window_from_prepared(
    prepared: dict[str, Any],
    cfg: dict[str, Any],
    rng: np.random.Generator,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    mel = prepared["mel"]
    labels = prepared["labels"]
    pages = prepared["pages"]
    frames = int(cfg["window_frames"])
    n_mels = int(cfg["n_mels"])
    total = mel.shape[0]
    if total <= frames:
        start = 0
    else:
        peaks = np.flatnonzero(labels >= 0.3)
        if peaks.size and rng.random() < 0.75:
            center = int(rng.choice(peaks))
            start = int(np.clip(center - frames // 2, 0, total - frames))
        else:
            start = int(rng.integers(0, total - frames + 1))
    mel_w = np.zeros((frames, n_mels), dtype=np.float32)
    target = np.zeros(frames, dtype=np.float32)
    piece = min(frames, total - start)
    # Left-pad a short take so the real audio sits at the end of the window.
    offset = frames - piece
    mel_w[offset:] = mel[start : start + piece]
    target[offset:] = labels[start : start + piece]
    if piece:
        peak_local = int(np.argmax(target))
        source_index = start + max(0, peak_local - offset)
        source_index = min(source_index, total - 1)
        page = int(pages[source_index])
    else:
        page = 0
    chart, mask = encode_page_context(prepared["chords"], prepared["key"], page, int(cfg["chart_len"]))
    return mel_w, chart, mask, target


def _blank_window(cfg: dict[str, Any]) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    frames = int(cfg["window_frames"])
    length = int(cfg["chart_len"])
    return (
        np.zeros((frames, int(cfg["n_mels"])), dtype=np.float32),
        np.zeros(length, dtype=np.int64),
        np.zeros(length, dtype=np.float32),
        np.zeros(frames, dtype=np.float32),
    )


def build_window(
    take: dict[str, Any],
    cfg: dict[str, Any],
    rng: np.random.Generator,
    train: bool = True,
    cache_dir: Path | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """One fixed-length window. Augment only this slice, not the whole take."""
    try:
        wave = load_aligned_wave(take, cfg, cache_dir)
    except FileNotFoundError:
        return _blank_window(cfg)
    sample_rate = int(cfg["sample_rate"])
    frames = int(cfg["window_frames"])
    events = _copy_events(take.get("events") or [])
    chords = _copy_chords(take.get("chords") or [])
    key = str(take.get("key") or "C")
    taps = expected_times_ms(events)
    duration_ms = max(float(take.get("duration_ms") or 0), len(wave) / sample_rate * 1000.0)
    window_ms = frames * float(cfg["hop_ms"])
    span_ms = window_ms * 1.25 + 500.0
    if taps and (not train or rng.random() < 0.75):
        center = float(rng.choice(np.asarray(taps, dtype=np.float64)))
    elif duration_ms > 0:
        center = float(rng.uniform(0.0, duration_ms))
    else:
        center = 0.0
    start_ms = center - span_ms / 2.0
    end_ms = start_ms + span_ms
    start = int(round(start_ms / 1000.0 * sample_rate))
    end = int(round(end_ms / 1000.0 * sample_rate))
    piece = np.zeros(max(1, end - start), dtype=np.float32)
    src_lo = max(0, start)
    src_hi = min(len(wave), end)
    if src_hi > src_lo:
        dest = src_lo - start
        piece[dest : dest + (src_hi - src_lo)] = wave[src_lo:src_hi]
    relative = []
    for event in events:
        copy = dict(event)
        copy["t"] = float(event.get("t", 0)) - start_ms
        relative.append(copy)
    if train and bool((cfg.get("augment") or {}).get("enabled", True)):
        piece, relative, chords, key = augment(piece, relative, chords, key, cfg, rng, sample_rate)
    mel = log_mel(piece, cfg)
    hop_ms = float(cfg["hop_ms"])
    prepared = {
        "mel": mel,
        "labels": soft_labels(
            expected_times_ms(relative),
            mel.shape[0],
            hop_ms,
            float(cfg["early_ms"]),
            float(cfg["late_ms"]),
            float(cfg["peak_early_ms"]),
        ),
        "pages": frame_pages(relative, mel.shape[0], hop_ms),
        "chords": chords,
        "key": key,
    }
    return window_from_prepared(prepared, cfg, rng)


class WindowDataset(Dataset):
    def __init__(
        self,
        takes: list[dict[str, Any]],
        cfg: dict[str, Any],
        train: bool = True,
        cache_dir: Path | None = None,
    ):
        self.takes = takes
        self.cfg = cfg
        self.train = train
        self.cache_dir = cache_dir
        self.per = max(1, int(cfg["windows_per_take"]))

    def __len__(self) -> int:
        return max(1, len(self.takes) * self.per)

    def __getitem__(self, index: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        if not self.takes:
            return _blank_window(self.cfg)
        take = self.takes[index % len(self.takes)]
        return build_window(take, self.cfg, np.random.default_rng(), train=self.train, cache_dir=self.cache_dir)


def collate(
    batch: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]],
) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor]:
    mel = torch.from_numpy(np.stack([item[0] for item in batch]))
    chart = torch.from_numpy(np.stack([item[1] for item in batch]))
    mask = torch.from_numpy(np.stack([item[2] for item in batch]))
    target = torch.from_numpy(np.stack([item[3] for item in batch]))
    return mel, chart, mask, target


def synthetic_takes(n_songs: int = 2, takes_per: int = 2, sample_rate: int = 16000) -> list[dict[str, Any]]:
    """Short sine takes with one tap at 2 seconds. No files and no S3."""
    takes: list[dict[str, Any]] = []
    seconds = 4.0
    count = int(sample_rate * seconds)
    time = np.arange(count, dtype=np.float32) / sample_rate
    first = np.sin(2 * np.pi * 261.63 * time) * 0.2
    second = np.sin(2 * np.pi * 440.0 * time) * 0.2
    split = count // 2
    wave = np.concatenate([first[:split], second[split:]]).astype(np.float32)
    chords = [
        {"symbol": "C", "page": 0, "line": 0},
        {"symbol": "G", "page": 0, "line": 0},
        {"symbol": "Am", "page": 1, "line": 0},
        {"symbol": "F", "page": 1, "line": 0},
    ]
    for song in range(n_songs):
        for take_index in range(takes_per):
            song_id = f"song-{song}"
            session_id = f"take-{take_index}"
            takes.append({
                "id": f"{song_id}/{session_id}",
                "song_id": song_id,
                "session_id": session_id,
                "title": "Synthetic",
                "key": "C",
                "chart_key": "C",
                "capo": 0,
                "mode": "train",
                "duration_ms": int(seconds * 1000),
                "events": [
                    {"t": 2000, "type": "should-turn", "page": 0},
                    {
                        "t": 2050,
                        "type": "manual-correction",
                        "direction": "next",
                        "source": "button",
                        "pageBefore": 0,
                        "pageAfter": 1,
                    },
                ],
                "chords": [dict(chord) for chord in chords],
                "audio": [],
                "wave": wave.copy(),
                "sr": sample_rate,
                "chart_source": "manifest",
                "finished": True,
            })
    return takes
