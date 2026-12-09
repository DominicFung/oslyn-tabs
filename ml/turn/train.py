"""Train the page-turn model on Apple MPS, CUDA, or CPU.

This is also the SageMaker entry. When ``SM_CHANNEL_TRAINING`` is set and
``--data`` is omitted, the dataset is read from that channel. Checkpoints go
to ``SM_MODEL_DIR`` when ``--checkpoint-dir`` is omitted. The same command
runs locally and inside a SageMaker PyTorch training job. No AWS resources
are created here.
"""

from __future__ import annotations

import json
import os
import random
from pathlib import Path
from typing import Any

import numpy as np
import torch
from torch.utils.data import DataLoader

from turn.config import load_config, output_dir, resolve_device, sagemaker_paths
from turn.data import WindowDataset, collate, split_takes, synthetic_takes
from turn.eligibility import prepare_recorded_takes
from turn.evaluate import evaluate_takes
from turn.export_onnx import export_model
from turn.model import build_model, parameter_count, turn_loss
from turn.scorecard import format_scorecard


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    root = path.parent
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        for item in record.get("audio") or []:
            audio_path = Path(item["path"])
            if not audio_path.is_absolute():
                item["path"] = str((root / audio_path).resolve())
        records.append(record)
    return records


def seed_all(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


def run_epoch(
    model: torch.nn.Module,
    loader: DataLoader,
    optimizer: torch.optim.Optimizer,
    cfg: dict[str, Any],
    device: torch.device,
) -> float:
    model.train()
    total = 0.0
    steps = 0
    for mel, chart, mask, target in loader:
        mel = mel.to(device)
        chart = chart.to(device)
        mask = mask.to(device)
        target = target.to(device)
        optimizer.zero_grad(set_to_none=True)
        logits, _hidden = model(mel, chart, mask)
        loss = turn_loss(logits, target, float(cfg["pos_weight"]))
        if not torch.isfinite(loss):
            raise RuntimeError("loss was not finite")
        loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        optimizer.step()
        total += float(loss.detach().cpu())
        steps += 1
    return total / max(steps, 1)


def save_checkpoint(
    path: Path,
    model: torch.nn.Module,
    cfg: dict[str, Any],
    epoch: int,
    scorecard: dict[str, Any] | None,
    split: dict[str, list[str]],
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    state = {key: value.detach().cpu() for key, value in model.state_dict().items()}
    torch.save(
        {
            "model": state,
            "config": cfg,
            "epoch": epoch,
            "scorecard": scorecard,
            "split": split,
        },
        path,
    )


def fit(
    model: torch.nn.Module,
    train_takes: list[dict[str, Any]],
    test_takes: list[dict[str, Any]],
    cfg: dict[str, Any],
    device: torch.device,
    checkpoint_dir: Path,
) -> dict[str, Any] | None:
    loader = DataLoader(
        WindowDataset(train_takes, cfg, train=True, cache_dir=Path(cfg["cache_dir"])),
        batch_size=int(cfg["batch_size"]),
        shuffle=True,
        num_workers=int(cfg["workers"]),
        collate_fn=collate,
        drop_last=False,
    )
    optimizer = torch.optim.Adam(
        model.parameters(),
        lr=float(cfg["lr"]),
        weight_decay=float(cfg["weight_decay"]),
    )
    split = {
        "train": [str(take["id"]) for take in train_takes],
        "test": [str(take["id"]) for take in test_takes],
    }
    best: float | None = None
    last_card: dict[str, Any] | None = None
    epochs = int(cfg["epochs"])
    for epoch in range(1, epochs + 1):
        loss = run_epoch(model, loader, optimizer, cfg, device)
        print(f"epoch {epoch}/{epochs}  loss {loss:.4f}")
        if test_takes:
            last_card = evaluate_takes(model, test_takes, cfg, device, Path(cfg["cache_dir"]))
            print(format_scorecard(last_card))
            score = last_card.get("mean_score")
            if score is not None and (best is None or score >= best):
                best = float(score)
                save_checkpoint(checkpoint_dir / "best.pt", model, cfg, epoch, last_card, split)
        save_checkpoint(checkpoint_dir / "last.pt", model, cfg, epoch, last_card, split)
    if last_card is not None:
        report_dirs = [checkpoint_dir]
        extra = output_dir()
        if extra is not None:
            report_dirs.append(extra)
        for directory in report_dirs:
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "scorecard.json").write_text(json.dumps(last_card, indent=2) + "\n", encoding="utf-8")
    return last_card


def main(argv: list[str] | None = None) -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Train the learned page-turn model.")
    parser.add_argument("--config", default="config/default.yaml")
    parser.add_argument("--data", default="", help="Dataset directory containing dataset.jsonl.")
    parser.add_argument("--checkpoint-dir", default="")
    parser.add_argument("--epochs", type=int, default=0)
    parser.add_argument("--device", default="")
    parser.add_argument("--holdout-song", default="")
    parser.add_argument("--batch-size", type=int, default=0)
    parser.add_argument("--lr", type=float, default=0.0)
    parser.add_argument("--synthetic", action="store_true", help="Train on tiny generated audio. No S3.")
    parser.add_argument("--export-onnx", default="", help="Also write an ONNX file to this path.")
    args = parser.parse_args(argv)

    data_arg, ckpt_arg = sagemaker_paths(args.data or None, args.checkpoint_dir or None)
    cfg = load_config(args.config if args.config and Path(args.config).is_file() else None)
    if args.epochs:
        cfg["epochs"] = args.epochs
    if args.device:
        cfg["device"] = args.device
    if args.holdout_song:
        cfg["holdout_song"] = args.holdout_song
    if args.batch_size:
        cfg["batch_size"] = args.batch_size
    if args.lr:
        cfg["lr"] = args.lr
    if args.synthetic:
        if not args.epochs:
            cfg["epochs"] = 2
        cfg["window_frames"] = min(int(cfg["window_frames"]), 40)
        cfg["windows_per_take"] = min(int(cfg["windows_per_take"]), 4)
        cfg["batch_size"] = min(int(cfg["batch_size"]), 4)
        if not ckpt_arg:
            ckpt_arg = "checkpoints/synthetic"
    if ckpt_arg:
        cfg["checkpoint_dir"] = ckpt_arg
    if os.environ.get("SM_MODEL_DIR") or os.environ.get("SM_CHANNEL_TRAINING"):
        cfg["cache_dir"] = str(Path(cfg["checkpoint_dir"]) / "cache")

    seed_all(int(cfg["seed"]))
    device = resolve_device(str(cfg["device"]))
    if args.synthetic:
        takes = synthetic_takes(sample_rate=int(cfg["sample_rate"]))
    else:
        if not data_arg:
            raise SystemExit("Pass --data, or set SM_CHANNEL_TRAINING. Use --synthetic to try the pipeline with no recordings.")
        jsonl = Path(data_arg) / "dataset.jsonl"
        if not jsonl.is_file():
            raise SystemExit(f"No dataset at {jsonl}. Run python -m turn.export_data first.")
        takes = prepare_recorded_takes(load_jsonl(jsonl), cfg)
        cfg["cache_dir"] = str(Path(data_arg) / "cache")
    train_takes, test_takes = split_takes(
        takes,
        holdout_song=str(cfg.get("holdout_song") or ""),
        fraction=float(cfg["holdout_fraction"]),
        seed=int(cfg["seed"]),
    )
    if not train_takes:
        if not takes:
            raise SystemExit("Nothing to train on. Every recording was shorter than the minimum or had too few taps.")
        raise SystemExit("Nothing to train on. The holdout contains every take.")
    model = build_model(cfg).to(device)
    print(
        f"device {device}  parameters {parameter_count(model)}  "
        f"train {len(train_takes)}  holdout {len(test_takes)}"
    )
    checkpoint_dir = Path(cfg["checkpoint_dir"])
    fit(model, train_takes, test_takes, cfg, device, checkpoint_dir)
    export_path = args.export_onnx
    if args.synthetic and not export_path:
        export_path = "exports/synthetic/turn_model.onnx"
    if export_path:
        written = export_model(model.cpu(), cfg, Path(export_path))
        print(f"onnx {written} ({written.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
