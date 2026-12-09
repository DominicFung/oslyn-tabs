"""Replay held-out takes and print a scorecard."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import torch

from turn.audio import load_aligned_wave, log_mel
from turn.chords import encode_page_context
from turn.manifest import expected_times_ms, frame_pages
from turn.model import PageTurnModel
from turn.scorecard import aggregate, pick_turns, score_turns


def predict_probs(
    model: PageTurnModel,
    mel: np.ndarray,
    pages: list[int],
    chords: list[dict[str, Any]],
    key: str,
    cfg: dict[str, Any],
    device: torch.device,
) -> np.ndarray:
    """Run the current page's chart on each stretch of frames. The app knows the page."""
    if mel.shape[0] == 0:
        return np.zeros(0, dtype=np.float32)
    model.eval()
    probs = np.zeros(mel.shape[0], dtype=np.float32)
    hidden: torch.Tensor | None = None
    start = 0
    chart_len = int(cfg["chart_len"])
    while start < mel.shape[0]:
        page = pages[start]
        end = start + 1
        while end < mel.shape[0] and pages[end] == page:
            end += 1
        chart, mask = encode_page_context(chords, key, page, chart_len)
        mel_t = torch.from_numpy(mel[start:end]).unsqueeze(0).to(device)
        chart_t = torch.from_numpy(chart).unsqueeze(0).to(device)
        mask_t = torch.from_numpy(mask).unsqueeze(0).to(device)
        if hidden is not None:
            hidden = hidden.to(device)
        with torch.no_grad():
            logits, hidden = model(mel_t, chart_t, mask_t, hidden)
        probs[start:end] = torch.sigmoid(logits).squeeze(0).cpu().numpy()
        start = end
    return probs


def score_take(
    model: PageTurnModel,
    take: dict[str, Any],
    cfg: dict[str, Any],
    device: torch.device,
    cache_dir: Path | None,
) -> dict[str, Any] | None:
    try:
        wave = load_aligned_wave(take, cfg, cache_dir)
    except FileNotFoundError as exc:
        print(f"skip {take.get('id')}: {exc}")
        return None
    mel = log_mel(wave, cfg)
    hop_ms = float(cfg["hop_ms"])
    pages = frame_pages(take.get("events") or [], mel.shape[0], hop_ms)
    probs = predict_probs(model, mel, pages, take.get("chords") or [], str(take.get("key") or "C"), cfg, device)
    predicted = pick_turns(probs.tolist(), hop_ms, float(cfg["threshold"]), float(cfg["cooldown_ms"]))
    report = score_turns(expected_times_ms(take.get("events") or []), predicted, float(cfg["match_window_ms"]))
    report["id"] = take.get("id")
    report["song_id"] = take.get("song_id")
    return report


def evaluate_takes(
    model: PageTurnModel,
    takes: list[dict[str, Any]],
    cfg: dict[str, Any],
    device: torch.device,
    cache_dir: Path | None = None,
) -> dict[str, Any]:
    reports = []
    for take in takes:
        report = score_take(model, take, cfg, device, cache_dir)
        if report is not None:
            reports.append(report)
    summary = aggregate(reports)
    summary["per_take"] = [
        {key: value for key, value in report.items() if key != "deltas"}
        for report in reports
    ]
    return summary


def main(argv: list[str] | None = None) -> None:
    import argparse
    import json

    from turn.config import load_config, resolve_device
    from turn.data import split_takes, synthetic_takes
    from turn.eligibility import prepare_recorded_takes
    from turn.model import build_model
    from turn.scorecard import format_scorecard
    from turn.train import load_jsonl

    parser = argparse.ArgumentParser(description="Score a checkpoint the way Follow me fixtures are scored.")
    parser.add_argument("--config", default="config/default.yaml")
    parser.add_argument("--data", default="data")
    parser.add_argument("--checkpoint", required=True)
    parser.add_argument("--holdout-song", default="")
    parser.add_argument("--device", default="")
    parser.add_argument("--all", action="store_true", help="Score every take, including training takes.")
    parser.add_argument("--synthetic", action="store_true")
    args = parser.parse_args(argv)
    try:
        blob = torch.load(args.checkpoint, map_location="cpu", weights_only=False)
    except TypeError:
        blob = torch.load(args.checkpoint, map_location="cpu")
    cfg = load_config(args.config if Path(args.config).is_file() else None)
    if isinstance(blob.get("config"), dict):
        from turn.config import deep_update
        deep_update(cfg, blob["config"])
    if args.device:
        cfg["device"] = args.device
    if args.holdout_song:
        cfg["holdout_song"] = args.holdout_song
    device = resolve_device(str(cfg["device"]))
    model = build_model(cfg)
    model.load_state_dict(blob["model"])
    model.to(device)
    if args.synthetic:
        takes = synthetic_takes(sample_rate=int(cfg["sample_rate"]))
    else:
        takes = prepare_recorded_takes(load_jsonl(Path(args.data) / "dataset.jsonl"), cfg)
    if args.all:
        chosen = takes
    elif blob.get("split") and not args.holdout_song:
        test_ids = set(blob["split"].get("test") or [])
        chosen = [take for take in takes if take["id"] in test_ids]
        if not chosen:
            _train, chosen = split_takes(takes, fraction=float(cfg["holdout_fraction"]), seed=int(cfg["seed"]))
    else:
        _train, chosen = split_takes(
            takes,
            holdout_song=str(cfg.get("holdout_song") or ""),
            fraction=float(cfg["holdout_fraction"]),
            seed=int(cfg["seed"]),
        )
    summary = evaluate_takes(model, chosen, cfg, device, Path(cfg["cache_dir"]))
    print(format_scorecard(summary))
    print(json.dumps({key: summary[key] for key in summary if key != "per_take"}))


if __name__ == "__main__":
    main()
