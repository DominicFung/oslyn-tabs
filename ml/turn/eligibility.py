"""Which recordings are long enough, and marked enough, to train on.

Files stay where they are. A take that fails is left out of the dataset index,
out of training, and out of holdout scoring.
"""

from __future__ import annotations

from typing import Any

from turn.manifest import expected_times_ms


def skip_reasons(take: dict[str, Any], cfg: dict[str, Any]) -> list[str]:
    """Empty when the take can train. Otherwise ``no taps`` and/or ``too short``."""
    min_taps = int(cfg.get("min_taps", 1))
    min_duration_s = float(cfg.get("min_duration_s", 0))
    reasons: list[str] = []
    taps = expected_times_ms(take.get("events") or [])
    if len(taps) < min_taps:
        if min_taps <= 1:
            reasons.append("no taps")
        else:
            reasons.append(f"fewer than {min_taps} taps")
    duration_ms = float(take.get("duration_ms") or 0)
    if min_duration_s > 0 and duration_ms < min_duration_s * 1000.0:
        reasons.append("too short")
    return reasons


def select_takes(
    takes: list[dict[str, Any]],
    cfg: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[tuple[dict[str, Any], list[str]]]]:
    kept: list[dict[str, Any]] = []
    skipped: list[tuple[dict[str, Any], list[str]]] = []
    for take in takes:
        reasons = skip_reasons(take, cfg)
        if reasons:
            skipped.append((take, reasons))
        else:
            kept.append(take)
    return kept, skipped


def format_skips(skipped: list[tuple[dict[str, Any], list[str]]]) -> str:
    """One line for the training log. A take can count under more than one reason."""
    if not skipped:
        return "skipped 0 takes"
    counts: dict[str, int] = {}
    for _take, reasons in skipped:
        for reason in reasons:
            counts[reason] = counts.get(reason, 0) + 1
    ordered = [reason for reason in ("no taps", "too short") if reason in counts]
    ordered += [reason for reason in counts if reason not in ordered]
    detail = ", ".join(f"{counts[reason]} {reason}" for reason in ordered)
    noun = "take" if len(skipped) == 1 else "takes"
    return f"skipped {len(skipped)} {noun}: {detail}"


def prepare_recorded_takes(takes: list[dict[str, Any]], cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Drop recordings that cannot train, and print how many and why."""
    kept, skipped = select_takes(takes, cfg)
    print(format_skips(skipped))
    return kept
