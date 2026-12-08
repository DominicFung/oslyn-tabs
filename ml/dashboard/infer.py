"""Run a checkpoint or an ONNX export over a take, or over the live mic.

Replay uses the same page-at-a-time forward pass as ``turn.evaluate``. The
live mic keeps the last three minutes, recomputes that buffer, and returns
the latest turn probability. Inference defaults to CPU so it can sit beside a
training job.
"""

from __future__ import annotations

import base64
import threading
from pathlib import Path
from typing import Any

import numpy as np

from turn.audio import load_aligned_wave, log_mel, resample_linear
from turn.chords import encode_page_context
from turn.config import deep_update, load_config, resolve_device
from turn.manifest import frame_pages
from turn.scorecard import pick_turns

LIVE_CAP = 16000 * 180


def list_models(ml_root: Path) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for folder in ("checkpoints", "exports", "runs"):
        root = ml_root / folder
        if not root.is_dir():
            continue
        for path in root.rglob("*"):
            if not path.is_file() or path.suffix.lower() not in {".pt", ".onnx"}:
                continue
            stat = path.stat()
            found.append({
                "path": path.relative_to(ml_root).as_posix(),
                "kind": "onnx" if path.suffix.lower() == ".onnx" else "checkpoint",
                "bytes": stat.st_size,
                "mtime": stat.st_mtime,
            })
    found.sort(key=lambda item: item["mtime"], reverse=True)
    return found


class _Bundle:
    def __init__(self, cfg: dict[str, Any], kind: str, runner: Any):
        self.cfg = cfg
        self.kind = kind
        self._runner = runner

    def probabilities(
        self,
        mel: np.ndarray,
        pages: list[int],
        chords: list[dict[str, Any]],
        key: str,
    ) -> np.ndarray:
        return self._runner(mel, pages, chords, key)


_CACHE: dict[tuple[str, float, str], _Bundle] = {}
_CACHE_LOCK = threading.Lock()


def _base_config(config_path: Path | None) -> dict[str, Any]:
    if config_path is not None and config_path.is_file():
        return load_config(config_path)
    return load_config(None)


def _torch_runner(model: Any, cfg: dict[str, Any], device: Any):
    import torch

    from turn.evaluate import predict_probs

    def run(mel: np.ndarray, pages: list[int], chords: list[dict[str, Any]], key: str) -> np.ndarray:
        return predict_probs(model, mel, pages, chords, key, cfg, device)

    return run


def _onnx_runner(session: Any, cfg: dict[str, Any]):
    def run(mel: np.ndarray, pages: list[int], chords: list[dict[str, Any]], key: str) -> np.ndarray:
        if mel.shape[0] == 0:
            return np.zeros(0, dtype=np.float32)
        probs = np.zeros(mel.shape[0], dtype=np.float32)
        hidden = np.zeros((1, 1, int(cfg["hidden"])), dtype=np.float32)
        chart_len = int(cfg["chart_len"])
        start = 0
        while start < mel.shape[0]:
            page = pages[start]
            end = start + 1
            while end < mel.shape[0] and pages[end] == page:
                end += 1
            chart, mask = encode_page_context(chords, key, int(page), chart_len)
            turn, hidden = session.run(
                None,
                {
                    "mel": mel[start:end][None, ...].astype(np.float32),
                    "chart": chart[None, ...].astype(np.int64),
                    "chart_mask": mask[None, ...].astype(np.float32),
                    "h0": hidden.astype(np.float32),
                },
            )
            hidden = np.asarray(hidden, dtype=np.float32)
            probs[start:end] = np.asarray(turn, dtype=np.float32).reshape(-1)[: end - start]
            start = end
        return probs

    return run


def load_bundle(path: Path, device_name: str, config_path: Path | None) -> _Bundle:
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"No model at {path.name}.")
    key = (str(path.resolve()), path.stat().st_mtime, device_name)
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached is not None:
            return cached
        if path.suffix.lower() == ".onnx":
            bundle = _load_onnx(path, config_path)
        else:
            bundle = _load_torch(path, device_name, config_path)
        _CACHE.clear()
        _CACHE[key] = bundle
        return bundle


def _load_torch(path: Path, device_name: str, config_path: Path | None) -> _Bundle:
    import torch

    from turn.model import build_model

    try:
        blob = torch.load(path, map_location="cpu", weights_only=False)
    except TypeError:
        blob = torch.load(path, map_location="cpu")
    cfg = _base_config(config_path)
    if isinstance(blob, dict) and isinstance(blob.get("config"), dict):
        deep_update(cfg, blob["config"])
    try:
        device = resolve_device(device_name or "cpu")
    except SystemExit as exc:
        raise ValueError(str(exc)) from exc
    model = build_model(cfg)
    state = blob["model"] if isinstance(blob, dict) and "model" in blob else blob
    model.load_state_dict(state)
    model.to(device)
    model.eval()
    return _Bundle(cfg, "checkpoint", _torch_runner(model, cfg, device))


def _load_onnx(path: Path, config_path: Path | None) -> _Bundle:
    import json

    import onnxruntime as ort

    cfg = _base_config(config_path)
    sidecar = path.with_suffix(".vocab.json")
    if sidecar.is_file():
        vocab = json.loads(sidecar.read_text(encoding="utf-8"))
        if isinstance(vocab, dict):
            for key in (
                "sample_rate", "hop_ms", "n_fft", "n_mels", "fmin", "fmax",
                "hidden", "chart_dim", "chart_len", "threshold", "cooldown_ms",
            ):
                if key in vocab:
                    cfg[key] = vocab[key]
    session = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
    return _Bundle(cfg, "onnx", _onnx_runner(session, cfg))


def _result(cfg: dict[str, Any], probs: np.ndarray, wave_len: int) -> dict[str, Any]:
    hop = float(cfg["hop_ms"])
    predicted = pick_turns(
        [float(value) for value in probs],
        hop,
        float(cfg["threshold"]),
        float(cfg["cooldown_ms"]),
    )
    rounded = [round(float(value), 4) for value in probs]
    return {
        "hopMs": hop,
        "threshold": float(cfg["threshold"]),
        "cooldownMs": float(cfg["cooldown_ms"]),
        "probs": rounded,
        "predictedMs": predicted,
        "frames": len(rounded),
        "durationMs": int(round(wave_len / float(cfg["sample_rate"]) * 1000.0)),
        "latest": rounded[-1] if rounded else 0.0,
    }


def trace_take(path: Path, take: dict[str, Any], device_name: str, config_path: Path | None) -> dict[str, Any]:
    bundle = load_bundle(path, device_name or "cpu", config_path)
    try:
        wave = load_aligned_wave(take, bundle.cfg, None)
    except RuntimeError as exc:
        raise ValueError(str(exc)) from exc
    mel = log_mel(wave, bundle.cfg)
    pages = frame_pages(take.get("events") or [], mel.shape[0], float(bundle.cfg["hop_ms"]))
    probs = bundle.probabilities(mel, pages, take.get("chords") or [], str(take.get("key") or "C"))
    result = _result(bundle.cfg, probs, len(wave))
    result["kind"] = bundle.kind
    return result


def _pcm_from_b64(payload: str, sample_rate: int) -> np.ndarray:
    if not payload:
        return np.zeros(0, dtype=np.float32)
    try:
        raw = base64.b64decode(payload, validate=True)
    except Exception as exc:
        raise ValueError("Audio was not valid base64.") from exc
    if len(raw) > 16000 * 2 * 30:
        raise ValueError("Send a shorter mic slice.")
    if len(raw) % 2:
        raw = raw[:-1]
    pcm = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    origin = int(sample_rate or 16000)
    if origin < 1000 or origin > 192000:
        raise ValueError("Sample rate is not usable.")
    if origin != 16000 and len(pcm):
        pcm = resample_linear(pcm, max(1, int(round(len(pcm) * 16000 / origin))))
    return np.asarray(pcm, dtype=np.float32)


def _trim(wave: np.ndarray, marks: list[tuple[int, int]]) -> tuple[np.ndarray, list[tuple[int, int]]]:
    if len(wave) <= LIVE_CAP:
        return wave, marks
    cut = len(wave) - LIVE_CAP
    page = marks[0][1] if marks else 0
    kept: list[tuple[int, int]] = []
    for at, marked in marks:
        if at <= cut:
            page = marked
        else:
            kept.append((at - cut, marked))
    return wave[cut:], [(0, page), *kept]


class LiveDesk:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[str, dict[str, Any]] = {}

    def push(
        self,
        token: str,
        pcm_b64: str,
        sample_rate: int,
        page: int,
        chords: list[dict[str, Any]],
        key: str,
        model_path: Path,
        reset: bool,
        device_name: str,
        config_path: Path | None,
    ) -> dict[str, Any]:
        samples = _pcm_from_b64(pcm_b64, sample_rate)
        page = max(0, int(page))
        with self._lock:
            session = None if reset else self._sessions.get(token)
            if session is None or session.get("model") != str(model_path):
                session = {"wave": np.zeros(0, dtype=np.float32), "marks": [(0, page)], "model": str(model_path)}
                self._sessions[token] = session
                while len(self._sessions) > 8:
                    self._sessions.pop(next(iter(self._sessions)))
            wave = session["wave"]
            marks: list[tuple[int, int]] = list(session["marks"])
            if not marks or marks[-1][1] != page:
                marks.append((len(wave), page))
            if len(samples):
                wave = np.concatenate([wave, samples]) if len(wave) else samples
            wave, marks = _trim(wave, marks)
            session["wave"] = wave
            session["marks"] = marks
        bundle = load_bundle(model_path, device_name or "cpu", config_path)
        if len(wave) < int(bundle.cfg["sample_rate"]) // 10:
            return {
                "latest": 0.0,
                "probs": [],
                "predictedMs": [],
                "frames": 0,
                "hopMs": float(bundle.cfg["hop_ms"]),
                "threshold": float(bundle.cfg["threshold"]),
                "cooldownMs": float(bundle.cfg["cooldown_ms"]),
            }
        events = _marks_to_events(marks)
        mel = log_mel(wave, bundle.cfg)
        pages = frame_pages(events, mel.shape[0], float(bundle.cfg["hop_ms"]))
        probs = bundle.probabilities(mel, pages, chords, key or "C")
        result = _result(bundle.cfg, probs, len(wave))
        tail = result["probs"][-200:]
        result["probs"] = tail
        result["probStart"] = result["frames"] - len(tail)
        result["kind"] = bundle.kind
        return result


def _marks_to_events(marks: list[tuple[int, int]]) -> list[dict[str, Any]]:
    if not marks:
        return []
    first = int(marks[0][1])
    events: list[dict[str, Any]] = [{
        "t": 0,
        "type": "page-change",
        "page": first,
        "pageBefore": first,
        "pageAfter": first,
    }]
    previous = first
    for sample, page in marks[1:]:
        page = int(page)
        events.append({
            "t": int(round(sample / 16000 * 1000)),
            "type": "page-change",
            "page": page,
            "pageBefore": previous,
            "pageAfter": page,
        })
        previous = page
    return events
