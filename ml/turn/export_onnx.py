"""Write an ONNX graph that onnxruntime-web can run.

Inputs are log-mel frames, chart token ids, a mask, and the GRU state.
Outputs are a per-frame turn probability and the next GRU state. The mel
frontend stays outside the graph so the file stays small and the runtime does
not need an STFT op. ``vocab.json`` beside the file records token ids and the
frontend constants.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import torch
from torch import nn

from turn.chords import vocab_document
from turn.model import PageTurnModel


class ProbabilityModel(nn.Module):
    def __init__(self, model: PageTurnModel):
        super().__init__()
        self.model = model

    def forward(
        self,
        mel: torch.Tensor,
        chart: torch.Tensor,
        chart_mask: torch.Tensor,
        h0: torch.Tensor,
    ) -> tuple[torch.Tensor, torch.Tensor]:
        logits, hidden = self.model(mel, chart, chart_mask, h0)
        return torch.sigmoid(logits), hidden


def export_model(model: PageTurnModel, cfg: dict[str, Any], path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    model.eval()
    wrapped = ProbabilityModel(model).eval()
    frames = 8
    chart_len = int(cfg["chart_len"])
    mel = torch.zeros(1, frames, int(cfg["n_mels"]))
    chart = torch.zeros(1, chart_len, dtype=torch.long)
    mask = torch.ones(1, chart_len)
    h0 = torch.zeros(1, 1, model.hidden)
    kwargs = dict(
        input_names=["mel", "chart", "chart_mask", "h0"],
        output_names=["turn", "hn"],
        dynamic_axes={
            "mel": {1: "time"},
            "turn": {1: "time"},
        },
        opset_version=17,
        do_constant_folding=True,
    )
    try:
        torch.onnx.export(wrapped, (mel, chart, mask, h0), str(path), dynamo=False, **kwargs)
    except TypeError:
        torch.onnx.export(wrapped, (mel, chart, mask, h0), str(path), **kwargs)
    sidecar = path.with_suffix(".vocab.json")
    sidecar.write_text(json.dumps(vocab_document(cfg), indent=2) + "\n", encoding="utf-8")
    return path


def _load_torch(path: Path) -> dict[str, Any]:
    try:
        return torch.load(path, map_location="cpu", weights_only=False)
    except TypeError:
        return torch.load(path, map_location="cpu")


def main(argv: list[str] | None = None) -> None:
    import argparse

    from turn.config import load_config
    from turn.model import build_model

    parser = argparse.ArgumentParser(description="Export a page-turn checkpoint to ONNX.")
    parser.add_argument("--checkpoint", required=True)
    parser.add_argument("--out", default="exports/turn_model.onnx")
    parser.add_argument("--config", default="")
    args = parser.parse_args(argv)
    blob = _load_torch(Path(args.checkpoint))
    cfg = load_config(args.config or None)
    if isinstance(blob.get("config"), dict):
        from turn.config import deep_update
        deep_update(cfg, blob["config"])
    model = build_model(cfg)
    model.load_state_dict(blob["model"])
    path = export_model(model, cfg, Path(args.out))
    print(f"wrote {path} ({path.stat().st_size} bytes)")
    print(f"wrote {path.with_suffix('.vocab.json')}")


if __name__ == "__main__":
    main()
