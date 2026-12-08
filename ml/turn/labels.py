"""Soft 'turn now' targets around the player's taps.

The peak is ``peak_early_ms`` before the tap, so a slightly early turn is a
full hit. The window opens ``early_ms`` before the tap and closes ``late_ms``
after it. Several taps on one frame take the larger weight.
"""

from __future__ import annotations

import math

import numpy as np


def soft_window(delta_ms: float, early_ms: float, late_ms: float, peak_early_ms: float) -> float:
    """``delta_ms`` is frame time minus tap time. Negative means the frame is early."""
    left = -float(early_ms)
    right = float(late_ms)
    peak = -float(peak_early_ms)
    if delta_ms < left or delta_ms > right:
        return 0.0
    if peak <= left:
        peak = left
    if right <= peak:
        right = peak
    if delta_ms <= peak:
        span = peak - left
        phase = 1.0 if span <= 0 else (delta_ms - left) / span
    else:
        span = right - peak
        phase = 1.0 if span <= 0 else (right - delta_ms) / span
    return 0.5 * (1.0 - math.cos(math.pi * phase))


def soft_labels(
    tap_times_ms: list[float],
    n_frames: int,
    hop_ms: float,
    early_ms: float,
    late_ms: float,
    peak_early_ms: float,
) -> np.ndarray:
    labels = np.zeros(n_frames, dtype=np.float32)
    if n_frames == 0 or not tap_times_ms:
        return labels
    for index in range(n_frames):
        frame_t = index * hop_ms
        weight = 0.0
        for tap in tap_times_ms:
            weight = max(weight, soft_window(frame_t - tap, early_ms, late_ms, peak_early_ms))
        labels[index] = weight
    return labels
