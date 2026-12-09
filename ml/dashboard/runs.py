"""One training, eval, export, or S3 job at a time, with a log on disk.

Each job is a subprocess of the same interpreter that is serving the desk, so
it uses the ``ml`` virtualenv. Checkpoints and the scorecard for a train stay
under ``runs/<id>/``, which is gitignored. Stopping the job signals its
process group.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dashboard.paths import SAFE_ID, relative_under

EPOCH_LINE = re.compile(r"epoch\s+(\d+)/(\d+)\s+loss\s+([0-9.eE+-]+)")
SUMMARY_KEYS = (
    "takes",
    "expected",
    "matched",
    "missed",
    "false_turns",
    "median_delta_sec",
    "median_lead_sec",
    "mean_score",
)
DEVICES = {"auto", "cpu", "mps", "cuda"}
KINDS = {"train", "evaluate", "export_onnx", "export_s3", "refresh_s3"}


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]


def _number(token: str | None) -> float | None:
    if token is None or token == "n/a":
        return None
    try:
        return float(token)
    except ValueError:
        return None


def parse_scorecard_text(lines: list[str]) -> dict[str, Any] | None:
    text = "\n".join(lines)
    matched = re.search(r"matched:\s+(\d+)\s+/\s+(\d+)", text)
    if not matched and "mean_score:" not in text:
        return None
    missed = re.search(r"missed:\s+(\d+)", text)
    false_turns = re.search(r"false_turns:\s+(\d+)", text)
    lead = re.search(r"median_lead_sec:\s+(\S+)", text)
    delta = re.search(r"median_delta_sec:\s+(\S+)", text)
    score = re.search(r"mean_score:\s+(\S+)", text)
    takes = re.search(r"takes:\s+(\d+)", text)
    card: dict[str, Any] = {
        "matched": int(matched.group(1)) if matched else None,
        "expected": int(matched.group(2)) if matched else None,
        "missed": int(missed.group(1)) if missed else None,
        "false_turns": int(false_turns.group(1)) if false_turns else None,
        "median_delta_sec": _number(delta.group(1) if delta else None),
        "median_lead_sec": _number(lead.group(1) if lead else None),
        "mean_score": _number(score.group(1) if score else None),
    }
    if takes:
        card["takes"] = int(takes.group(1))
    return card


def summary_card(card: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(card, dict):
        return None
    return {key: card.get(key) for key in SUMMARY_KEYS if key in card}


def _flag_value(value: str, label: str) -> str:
    text = str(value or "").strip()
    if any(ord(ch) < 32 for ch in text) or text.startswith("-"):
        raise ValueError(f"{label} is not a usable value.")
    return text


def clean_options(kind: str, raw: dict[str, Any] | None, ml_root: Path) -> dict[str, Any]:
    if kind not in KINDS:
        raise ValueError("Job must be train, evaluate, export_onnx, export_s3, or refresh_s3.")
    body = raw or {}
    device = str(body.get("device") or "cpu")
    if device not in DEVICES:
        raise ValueError("Device must be auto, cpu, mps, or cuda.")
    options: dict[str, Any] = {
        "device": device,
        "synthetic": bool(body.get("synthetic")),
        "exportOnnx": bool(body.get("exportOnnx")),
        "scoreAll": bool(body.get("scoreAll")),
        "data": "data",
        "config": "config/default.yaml",
    }
    if body.get("epochs") not in (None, "", 0):
        epochs = int(body["epochs"])
        if epochs < 1 or epochs > 500:
            raise ValueError("Epochs must be between 1 and 500.")
        options["epochs"] = epochs
    if body.get("batchSize") not in (None, "", 0):
        batch = int(body["batchSize"])
        if batch < 1 or batch > 256:
            raise ValueError("Batch size must be between 1 and 256.")
        options["batchSize"] = batch
    if body.get("lr") not in (None, "", 0):
        lr = float(body["lr"])
        if not 0 < lr < 1:
            raise ValueError("Learning rate must be between 0 and 1.")
        options["lr"] = lr
    holdout = str(body.get("holdoutSong") or "").strip()
    if holdout:
        if not SAFE_ID.fullmatch(holdout):
            raise ValueError("Holdout song id has unexpected characters.")
        options["holdoutSong"] = holdout
    checkpoint = str(body.get("checkpoint") or "").strip()
    if checkpoint:
        relative_under(ml_root, checkpoint)
        options["checkpoint"] = checkpoint
    song_ids = []
    for song_id in body.get("songIds") or []:
        text = str(song_id or "").strip()
        if not SAFE_ID.fullmatch(text):
            raise ValueError(f"Song id {text!r} has unexpected characters.")
        if text not in song_ids:
            song_ids.append(text)
    options["songIds"] = song_ids
    options["bucket"] = _flag_value(str(body.get("bucket") or ""), "Bucket") if body.get("bucket") else ""
    options["profile"] = _flag_value(str(body.get("profile") or ""), "Profile") if body.get("profile") else ""
    region = str(body.get("region") or "us-east-1").strip() or "us-east-1"
    options["region"] = _flag_value(region, "Region")
    mode = str(body.get("mode") or "all")
    if mode not in {"all", "train", "follow"}:
        raise ValueError("Mode must be all, train, or follow.")
    options["mode"] = mode
    return options


def build_argv(kind: str, options: dict[str, Any], run_dir: Path, python: str | None = None) -> list[str]:
    py = python or sys.executable
    config = str(options.get("config") or "config/default.yaml")
    if kind == "train":
        command = [
            py, "-m", "turn.train",
            "--config", config,
            "--checkpoint-dir", str(run_dir / "checkpoints"),
            "--device", str(options.get("device") or "cpu"),
        ]
        if options.get("synthetic"):
            command.append("--synthetic")
        else:
            command += ["--data", str(options.get("data") or "data")]
        if options.get("epochs"):
            command += ["--epochs", str(int(options["epochs"]))]
        if options.get("batchSize"):
            command += ["--batch-size", str(int(options["batchSize"]))]
        if options.get("lr"):
            command += ["--lr", str(float(options["lr"]))]
        if options.get("holdoutSong"):
            command += ["--holdout-song", str(options["holdoutSong"])]
        if options.get("exportOnnx"):
            command += ["--export-onnx", str(run_dir / "turn_model.onnx")]
        return command
    if kind == "evaluate":
        if not options.get("checkpoint"):
            raise ValueError("Choose a checkpoint to evaluate.")
        command = [
            py, "-m", "turn.evaluate",
            "--config", config,
            "--data", str(options.get("data") or "data"),
            "--checkpoint", str(options["checkpoint"]),
            "--device", str(options.get("device") or "cpu"),
        ]
        if options.get("holdoutSong"):
            command += ["--holdout-song", str(options["holdoutSong"])]
        if options.get("scoreAll"):
            command.append("--all")
        if options.get("synthetic"):
            command.append("--synthetic")
        return command
    if kind == "export_onnx":
        if not options.get("checkpoint"):
            raise ValueError("Choose a checkpoint to export.")
        out = run_dir / "turn_model.onnx"
        return [
            py, "-m", "turn.export_onnx",
            "--checkpoint", str(options["checkpoint"]),
            "--config", config,
            "--out", str(out),
        ]
    if kind == "export_s3":
        if not options.get("songIds"):
            raise ValueError("Choose at least one song to export.")
        if not options.get("bucket"):
            raise ValueError("Set a bucket name or OSLYN_BUCKET.")
        command = [
            py, "-m", "turn.export_data",
            "--out", str(options.get("data") or "data"),
            "--mode", str(options.get("mode") or "all"),
            "--region", str(options.get("region") or "us-east-1"),
            "--bucket", str(options["bucket"]),
        ]
        if options.get("profile"):
            command += ["--profile", str(options["profile"])]
        for song_id in options["songIds"]:
            command += ["--song-id", song_id]
        return command
    if kind == "refresh_s3":
        if not options.get("bucket"):
            raise ValueError("Set a bucket name or OSLYN_BUCKET.")
        command = [
            py, "-m", "turn.export_data",
            "--refresh",
            "--out", str(options.get("data") or "data"),
            "--mode", str(options.get("mode") or "all"),
            "--region", str(options.get("region") or "us-east-1"),
            "--bucket", str(options["bucket"]),
        ]
        if options.get("profile"):
            command += ["--profile", str(options["profile"])]
        return command
    raise ValueError(f"Unknown job {kind}.")


class RunManager:
    def __init__(self, runs_dir: Path, ml_root: Path):
        self.runs_dir = Path(runs_dir)
        self.ml_root = Path(ml_root)
        self._lock = threading.Lock()
        self._runs: dict[str, dict[str, Any]] = {}
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self._recover()

    def _recover(self) -> None:
        for meta_path in sorted(self.runs_dir.glob("*/meta.json")):
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(meta, dict) or not meta.get("id"):
                continue
            if meta.get("status") == "running":
                meta["status"] = "interrupted"
                meta["ended"] = meta.get("ended") or _now()
                self._write_meta(meta)
            meta["metrics"] = self._read_json(meta_path.parent / "metrics.json") or {"epochs": []}
            stored = self._read_json(meta_path.parent / "scorecard.json")
            if stored:
                meta["scorecard"] = summary_card(stored) or stored
            self._runs[str(meta["id"])] = meta

    def _read_json(self, path: Path) -> dict[str, Any] | None:
        if not path.is_file():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return payload if isinstance(payload, dict) else None

    def _write_meta(self, run: dict[str, Any]) -> None:
        directory = self.runs_dir / str(run["id"])
        directory.mkdir(parents=True, exist_ok=True)
        public = self.view(run)
        (directory / "meta.json").write_text(json.dumps(public, indent=2) + "\n", encoding="utf-8")

    def view(self, run: dict[str, Any]) -> dict[str, Any]:
        keys = (
            "id", "kind", "status", "started", "ended", "command", "options",
            "metrics", "scorecard", "exitCode", "error",
        )
        public = {key: run.get(key) for key in keys if key in run}
        public.setdefault("metrics", {"epochs": []})
        return public

    def list_runs(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = [self.view(run) for run in self._runs.values()]
        rows.sort(key=lambda row: str(row.get("started") or ""), reverse=True)
        return rows

    def get(self, run_id: str) -> dict[str, Any]:
        with self._lock:
            run = self._runs.get(run_id)
            if run is None:
                raise FileNotFoundError(f"No run {run_id}.")
            return self.view(run)

    def _check_ready(self, kind: str, options: dict[str, Any]) -> None:
        if kind == "train" and not options.get("synthetic"):
            if not (self.ml_root / "data" / "dataset.jsonl").is_file():
                raise ValueError("No dataset yet. Record a take or export from S3 first.")
        if kind == "evaluate" and not options.get("synthetic"):
            if not options.get("checkpoint"):
                raise ValueError("Choose a checkpoint to evaluate.")
            if not (self.ml_root / str(options["checkpoint"])).is_file():
                raise ValueError(f"No checkpoint at {options['checkpoint']}.")
            if not (self.ml_root / "data" / "dataset.jsonl").is_file():
                raise ValueError("No dataset yet. Record a take or export from S3 first.")
        if kind == "export_onnx":
            if not options.get("checkpoint") or not (self.ml_root / str(options["checkpoint"])).is_file():
                raise ValueError("Choose a checkpoint that is already on disk.")
        if kind in {"export_s3", "refresh_s3"} and not options.get("bucket"):
            bucket = os.environ.get("OSLYN_BUCKET", "").strip()
            if not bucket:
                raise ValueError("Set a bucket name or OSLYN_BUCKET.")
            options["bucket"] = bucket

    def start(self, kind: str, raw: dict[str, Any] | None) -> dict[str, Any]:
        options = clean_options(kind, raw, self.ml_root)
        self._check_ready(kind, options)
        run_id = _stamp()
        run_dir = self.runs_dir / run_id
        argv = build_argv(kind, options, run_dir)
        return self.spawn(kind, argv, options, run_id=run_id)

    def spawn(
        self,
        kind: str,
        argv: list[str],
        options: dict[str, Any] | None = None,
        run_id: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if any(run.get("status") == "running" for run in self._runs.values()):
                raise ValueError("A job is already running. Stop it before starting another.")
            run_id = run_id or _stamp()
            directory = self.runs_dir / run_id
            directory.mkdir(parents=True, exist_ok=True)
            log_path = directory / "log.txt"
            log_path.write_text("", encoding="utf-8")
            env = os.environ.copy()
            env["PYTHONUNBUFFERED"] = "1"
            proc = subprocess.Popen(
                argv,
                cwd=str(self.ml_root),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                env=env,
            )
            run: dict[str, Any] = {
                "id": run_id,
                "kind": kind,
                "status": "running",
                "started": _now(),
                "ended": None,
                "command": argv,
                "options": options or {},
                "metrics": {"epochs": []},
                "scorecard": None,
                "exitCode": None,
                "error": None,
                "proc": proc,
                "stop_requested": False,
                "_card_lines": [],
            }
            self._runs[run_id] = run
            self._write_meta(run)
        thread = threading.Thread(target=self._pump, args=(run_id,), name=f"run-{run_id}", daemon=True)
        thread.start()
        run["thread"] = thread
        return self.view(run)

    def _ingest(self, run: dict[str, Any], line: str) -> None:
        found = EPOCH_LINE.search(line)
        if found:
            run["metrics"]["epochs"].append({
                "epoch": int(found.group(1)),
                "epochs": int(found.group(2)),
                "loss": float(found.group(3)),
            })
            metrics_path = self.runs_dir / str(run["id"]) / "metrics.json"
            metrics_path.write_text(json.dumps(run["metrics"], indent=2) + "\n", encoding="utf-8")
        stripped = line.strip()
        if stripped.startswith(("{")) and stripped.endswith("}"):
            try:
                payload = json.loads(stripped)
            except json.JSONDecodeError:
                payload = None
            if isinstance(payload, dict) and ("mean_score" in payload or "matched" in payload):
                run["scorecard"] = summary_card(payload) or payload
                self._write_score(run, payload)
                return
        if stripped.startswith(("takes:", "matched:", "missed:", "false_turns:", "median_", "mean_score:")):
            run["_card_lines"].append(stripped)
        if stripped.startswith("mean_score:"):
            parsed = parse_scorecard_text(run["_card_lines"])
            run["_card_lines"] = []
            if parsed:
                run["scorecard"] = summary_card(parsed) or parsed
                self._write_score(run, parsed)

    def _write_score(self, run: dict[str, Any], card: dict[str, Any]) -> None:
        path = self.runs_dir / str(run["id"]) / "scorecard.json"
        path.write_text(json.dumps(card, indent=2) + "\n", encoding="utf-8")

    def _pump(self, run_id: str) -> None:
        with self._lock:
            run = self._runs[run_id]
            proc = run["proc"]
        log_path = self.runs_dir / run_id / "log.txt"
        assert proc.stdout is not None
        with log_path.open("a", encoding="utf-8") as handle:
            for raw in proc.stdout:
                line = raw.decode("utf-8", errors="replace")
                handle.write(line)
                handle.flush()
                with self._lock:
                    self._ingest(run, line)
        code = proc.wait()
        with self._lock:
            self._finish(run, code)

    def _finish(self, run: dict[str, Any], code: int) -> None:
        checkpoint_card = self._read_json(self.runs_dir / str(run["id"]) / "checkpoints" / "scorecard.json")
        if checkpoint_card:
            run["scorecard"] = summary_card(checkpoint_card) or checkpoint_card
            self._write_score(run, checkpoint_card)
        if run.get("stop_requested"):
            run["status"] = "stopped"
        elif code == 0:
            run["status"] = "done"
        else:
            run["status"] = "failed"
            run["error"] = f"Exited {code}."
        run["exitCode"] = code
        run["ended"] = _now()
        run["proc"] = None
        self._write_meta(run)

    def stop(self, run_id: str) -> dict[str, Any]:
        with self._lock:
            run = self._runs.get(run_id)
            if run is None:
                raise FileNotFoundError(f"No run {run_id}.")
            proc = run.get("proc")
            run["stop_requested"] = True
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                proc.terminate()
            deadline = time.time() + 3
            while time.time() < deadline and proc.poll() is None:
                time.sleep(0.05)
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    proc.kill()
        thread = run.get("thread")
        if thread is not None:
            thread.join(timeout=5)
        return self.get(run_id)

    def wait(self, run_id: str, timeout: float) -> dict[str, Any]:
        deadline = time.time() + timeout
        while time.time() < deadline:
            view = self.get(run_id)
            if view.get("status") != "running":
                return view
            time.sleep(0.05)
        raise TimeoutError(f"Run {run_id} is still running.")

    def read_log(self, run_id: str, offset: int) -> dict[str, Any]:
        view = self.get(run_id)
        path = self.runs_dir / run_id / "log.txt"
        text = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
        if offset < 0 or offset > len(text):
            offset = 0
        chunk = text[offset:offset + 80_000]
        nxt = offset + len(chunk)
        return {
            "id": run_id,
            "text": chunk,
            "offset": nxt,
            "done": nxt >= len(text),
            "status": view.get("status"),
            "metrics": view.get("metrics") or {"epochs": []},
            "scorecard": view.get("scorecard"),
            "exitCode": view.get("exitCode"),
            "error": view.get("error"),
        }
