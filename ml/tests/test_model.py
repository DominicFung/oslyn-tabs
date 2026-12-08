import numpy as np
import torch

from turn.config import load_config
from turn.export_onnx import ProbabilityModel, export_model
from turn.model import build_model, parameter_count, turn_loss
from turn.scorecard import aggregate, score_turns


def test_model_shapes_are_causal_and_small():
    cfg = load_config()
    model = build_model(cfg)
    count = parameter_count(model)
    assert 10_000 < count < 1_000_000
    model.eval()
    mel = torch.randn(2, 20, cfg["n_mels"])
    chart = torch.randint(0, 10, (2, cfg["chart_len"]))
    mask = torch.ones(2, cfg["chart_len"])
    logits, hidden = model(mel, chart, mask)
    assert logits.shape == (2, 20)
    assert hidden.shape == (1, 2, cfg["hidden"])
    mel2 = mel.clone()
    mel2[:, 12:] = torch.randn_like(mel2[:, 12:])
    logits2, _hidden2 = model(mel2, chart, mask)
    assert torch.allclose(logits[:, :12], logits2[:, :12], atol=1e-5)
    loss = turn_loss(logits, torch.zeros_like(logits), pos_weight=8)
    loss.backward()
    grads = [param.grad for param in model.parameters() if param.grad is not None]
    assert grads
    assert all(torch.isfinite(grad).all() for grad in grads)


def test_scorecard_matches_the_follower_windows():
    # 5 second match window, same sign as follow.ts deltaSec (negative = early).
    report = score_turns([1000, 5000], [900, 12000])
    assert report["matched"] == 1
    assert report["missed"] == 1
    assert report["false_turns"] == 1
    assert abs(report["median_delta_sec"] + 0.1) < 1e-9
    assert abs(report["median_lead_sec"] - 0.1) < 1e-9
    perfect = score_turns([1000], [1000])
    assert perfect["score"] == 1
    empty = score_turns([], [])
    assert empty["score"] == 1
    summary = aggregate([report, perfect])
    assert summary["matched"] == 2
    assert summary["missed"] == 1
    assert summary["false_turns"] == 1


def test_onnx_roundtrip(tmp_path):
    cfg = load_config()
    cfg["hidden"] = 16
    cfg["chart_dim"] = 16
    cfg["chart_len"] = 8
    model = build_model(cfg).eval()
    path = export_model(model, cfg, tmp_path / "turn.onnx")
    assert path.is_file()
    assert path.stat().st_size < 5_000_000
    assert path.with_suffix(".vocab.json").is_file()
    import onnxruntime as ort

    session = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
    mel = np.zeros((1, 6, cfg["n_mels"]), np.float32)
    chart = np.zeros((1, 8), np.int64)
    mask = np.ones((1, 8), np.float32)
    h0 = np.zeros((1, 1, 16), np.float32)
    turn, hidden = session.run(None, {"mel": mel, "chart": chart, "chart_mask": mask, "h0": h0})
    assert turn.shape == (1, 6)
    assert hidden.shape == (1, 1, 16)
    with torch.no_grad():
        ref, ref_h = ProbabilityModel(model)(
            torch.from_numpy(mel),
            torch.from_numpy(chart),
            torch.from_numpy(mask),
            torch.from_numpy(h0),
        )
    assert np.allclose(turn, ref.numpy(), atol=1e-4)
    assert np.allclose(hidden, ref_h.numpy(), atol=1e-4)
