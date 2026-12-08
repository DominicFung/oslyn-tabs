"""Scorecard in the same terms as ``scoreSession`` in ``web/core/follow.ts``.

A predicted turn within 5 seconds of an expected tap is a match. ``delta`` is
predicted minus expected, in seconds, so a negative delta is an early turn
(the follower's ``deltaSec``). ``lead`` is the opposite: how many seconds the
model is ahead of the tap. The 0-1 score uses the same penalties as the
fixture replay: 0.4 for a miss, up to 0.3 for timing, 0.25 per false turn.
"""

from __future__ import annotations

from typing import Any


def median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return 0.5 * (ordered[mid - 1] + ordered[mid])


def pick_turns(probs: list[float], hop_ms: float, threshold: float, cooldown_ms: float) -> list[float]:
    times: list[float] = []
    last = -1.0e18
    count = len(probs)
    for index, prob in enumerate(probs):
        time_ms = index * hop_ms
        if prob < threshold or time_ms - last < cooldown_ms:
            continue
        left = probs[index - 1] if index else -1.0
        right = probs[index + 1] if index + 1 < count else -1.0
        if prob >= left and prob >= right:
            times.append(float(time_ms))
            last = time_ms
    return times


def score_turns(
    expected_ms: list[float],
    predicted_ms: list[float],
    match_window_ms: float = 5000,
) -> dict[str, Any]:
    used: set[int] = set()
    deltas: list[float] = []
    missed = 0
    for expected in expected_ms:
        best = -1
        best_gap = 1.0e18
        for index, predicted in enumerate(predicted_ms):
            if index in used:
                continue
            gap = abs(predicted - expected)
            if gap < best_gap:
                best_gap = gap
                best = index
        if best < 0 or best_gap > match_window_ms:
            missed += 1
            continue
        used.add(best)
        deltas.append((predicted_ms[best] - expected) / 1000.0)
    false_turns = [predicted for index, predicted in enumerate(predicted_ms) if index not in used]
    matched = len(deltas)
    score = 1.0
    for delta in deltas:
        score -= min(0.3, abs(delta) / 10.0)
    score -= 0.4 * missed
    score -= min(0.5, 0.25 * len(false_turns))
    if not expected_ms and not predicted_ms:
        score = 1.0
    score = max(0.0, min(1.0, score))
    leads = [-delta for delta in deltas]
    return {
        "expected": len(expected_ms),
        "matched": matched,
        "missed": missed,
        "false_turns": len(false_turns),
        "false_times_ms": false_turns,
        "median_delta_sec": median(deltas),
        "median_lead_sec": median(leads),
        "deltas": deltas,
        "score": score,
    }


def aggregate(reports: list[dict[str, Any]]) -> dict[str, Any]:
    deltas: list[float] = []
    matched = missed = false_turns = expected = 0
    scores: list[float] = []
    for report in reports:
        matched += int(report["matched"])
        missed += int(report["missed"])
        false_turns += int(report["false_turns"])
        expected += int(report["expected"])
        deltas.extend(report.get("deltas") or [])
        scores.append(float(report["score"]))
    mean_score = sum(scores) / len(scores) if scores else None
    return {
        "takes": len(reports),
        "expected": expected,
        "matched": matched,
        "missed": missed,
        "false_turns": false_turns,
        "median_delta_sec": median(deltas),
        "median_lead_sec": median([-delta for delta in deltas]),
        "mean_score": mean_score,
    }


def format_scorecard(summary: dict[str, Any]) -> str:
    def num(value: Any, digits: int = 3) -> str:
        if value is None:
            return "n/a"
        return f"{float(value):.{digits}f}"

    lines = [
        f"takes: {summary.get('takes', 0)}",
        f"matched: {summary.get('matched', 0)} / {summary.get('expected', 0)}",
        f"missed: {summary.get('missed', 0)}",
        f"false_turns: {summary.get('false_turns', 0)}",
        f"median_delta_sec: {num(summary.get('median_delta_sec'))}  (negative means ahead of the tap, same sign as follow.ts)",
        f"median_lead_sec: {num(summary.get('median_lead_sec'))}  (positive means the model leads the tap)",
        f"mean_score: {num(summary.get('mean_score'))}  (mean of per-take scores, same penalties as scoreSession)",
    ]
    return "\n".join(lines)
