"""Dashboard takes match the Train me files, and jobs can be started and stopped."""

from __future__ import annotations

import base64
import io
import json
import math
import struct
import sys
import threading
import wave
from pathlib import Path

import pytest

from dashboard.charts import build_chart, page_sheet
from dashboard.infer import LiveDesk, trace_take
from dashboard.paths import require_id
from dashboard.runs import RunManager, build_argv, clean_options
from dashboard.server import App, make_server
from dashboard.takes import TakeStore
from turn.audio import decode_audio
from turn.chart import parse_chord_sheet
from turn.chords import degree_sequence
from turn.manifest import expected_times_ms, load_take_directory


SHEET = "\n".join([
    "[Verse]",
    "D    A",
    "Light of the world",
    "",
    "G    D",
    "Sing hallelujah",
    "C    G",
    "again",
    "A    D",
    "and again",
])


def tone_wav(seconds: float = 0.4, rate: int = 16000) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        frames = bytearray()
        for index in range(int(seconds * rate)):
            value = int(6000 * math.sin(2 * math.pi * 220 * index / rate))
            frames += struct.pack("<h", value)
        handle.writeframes(bytes(frames))
    return buffer.getvalue()


def test_pages_match_the_sheet_parser_and_the_sounding_key():
    pages, chords = page_sheet(SHEET)
    assert chords == parse_chord_sheet(SHEET)
    assert pages[0]["lines"][0].strip().startswith("D")
    assert any("Light of the world" in line for line in pages[0]["lines"])
    assert pages[-1]["page"] == chords[-1]["page"]
    built = build_chart(SHEET, "D", "E")
    assert degree_sequence(built["chords"], "E") == degree_sequence(chords, "D")
    assert built["chords"][0]["symbol"].startswith("E")


def test_take_files_match_manifest_reader(tmp_path: Path):
    store = TakeStore(tmp_path / "data")
    audio = base64.b64encode(tone_wav()).decode("ascii")
    common = {
        "songId": "song-1",
        "sessionId": "sess-1",
        "title": "Demo",
        "chartKey": "G",
        "key": "E",
        "capo": 2,
        "recordedAt": "2026-12-08T21:45:00.123Z",
        "source": "mic",
        "audioExt": "wav",
        "audioBase64": audio,
        "chords": [
            {"symbol": "E", "page": 0, "line": 0},
            {"symbol": "B", "page": 0, "line": 0},
            {"symbol": "A", "page": 1, "line": 0},
        ],
        "pages": [{"page": 0, "lines": ["E    B"]}, {"page": 1, "lines": ["A"]}],
    }
    store.write_chunk({
        **common,
        "part": 1,
        "start": 0,
        "end": 1000,
        "finished": False,
        "events": [
            {"t": 400, "type": "should-turn", "page": 0},
            {
                "t": 500,
                "type": "manual-correction",
                "direction": "next",
                "source": "key",
                "pageBefore": 0,
                "pageAfter": 1,
                "page": 1,
            },
        ],
    })
    store.write_chunk({
        **common,
        "part": 2,
        "start": 1000,
        "end": 31000,
        "finished": True,
        "events": [
            {
                "t": 1600,
                "type": "manual-correction",
                "direction": "next",
                "source": "button",
                "pageBefore": 1,
                "pageAfter": 2,
                "page": 2,
            },
            {
                "t": 1800,
                "type": "manual-correction",
                "direction": "next",
                "source": "key",
                "pageBefore": 2,
                "pageAfter": 3,
                "page": 3,
            },
            {
                "t": 2000,
                "type": "manual-correction",
                "direction": "prev",
                "source": "key",
                "pageBefore": 3,
                "pageAfter": 2,
                "page": 2,
            },
        ],
    })
    directory = store.take_dir("song-1", "sess-1")
    assert (directory / "manifest.json").is_file()
    assert (directory / "part-0001.json").is_file()
    assert (directory / "part-0001.wav").is_file()
    assert (directory / "part-0002.json").is_file()
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["mode"] == "train"
    assert manifest["version"] == 1
    assert manifest["finished"] is True
    assert manifest["key"] == "E"
    assert manifest["capo"] == 2
    assert [chunk["session"] for chunk in manifest["chunks"]] == ["part-0001.json", "part-0002.json"]
    assert manifest["chunks"][0]["audio"] == "part-0001.wav"
    loaded = load_take_directory(directory)
    assert loaded is not None
    assert loaded["mode"] == "train"
    assert expected_times_ms(loaded["events"]) == [400, 1600]
    assert len(loaded["audio"]) == 2
    rows, hidden = store.list_takes()
    assert hidden == 0
    assert rows[0]["taps"] == 2
    assert rows[0]["source"] == "mic"
    assert rows[0]["durationMs"] == 31000
    saved = json.loads((store.root / "dataset.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert saved["id"] == "song-1/sess-1"
    assert not Path(saved["audio"][0]["path"]).is_absolute()
    decoded = decode_audio(store.root / saved["audio"][0]["path"], 16000)
    assert decoded.shape[0] > 0
    store.set_notes("song-1", "sess-1", ["room noise"], True)
    assert store.list_takes()[0][0]["excluded"] is True
    assert store.list_takes()[0][0]["tags"] == ["room noise"]
    assert "song-1/sess-1" not in (store.root / "dataset.jsonl").read_text(encoding="utf-8")
    with pytest.raises(ValueError):
        store.write_chunk({**common, "songId": "../etc", "part": 1, "start": 0, "end": 1, "events": []})
    with pytest.raises(ValueError):
        require_id("a/b", "songId")


def test_job_commands_and_process_control(tmp_path: Path):
    run_dir = tmp_path / "runs" / "job"
    argv = build_argv(
        "train",
        {
            "synthetic": True,
            "device": "cpu",
            "epochs": 2,
            "holdoutSong": "song-9",
            "exportOnnx": True,
            "batchSize": 4,
            "lr": 0.01,
            "config": "config/default.yaml",
        },
        run_dir,
        python="python",
    )
    assert argv[:3] == ["python", "-m", "turn.train"]
    assert "--synthetic" in argv
    assert argv[argv.index("--device") + 1] == "cpu"
    assert argv[argv.index("--epochs") + 1] == "2"
    assert argv[argv.index("--holdout-song") + 1] == "song-9"
    assert argv[argv.index("--checkpoint-dir") + 1] == str(run_dir / "checkpoints")
    assert "--export-onnx" in argv
    export = build_argv(
        "export_s3",
        {"songIds": ["song-1"], "bucket": "the-bucket", "profile": "a1", "region": "us-east-1", "mode": "train", "data": "data"},
        run_dir,
        python="python",
    )
    assert export[export.index("--bucket") + 1] == "the-bucket"
    assert "--song-id" in export and "song-1" in export
    with pytest.raises(ValueError):
        clean_options("train", {"device": "gpu"}, tmp_path)
    with pytest.raises(ValueError):
        clean_options("train", {"epochs": 9000}, tmp_path)
    with pytest.raises(ValueError):
        clean_options("evaluate", {"checkpoint": "../secret.pt"}, tmp_path)

    manager = RunManager(tmp_path / "runs", tmp_path)
    score = "\n".join([
        "print('epoch 1/2  loss 1.2500', flush=True)",
        "print('takes: 1', flush=True)",
        "print('matched: 1 / 2', flush=True)",
        "print('missed: 1', flush=True)",
        "print('false_turns: 0', flush=True)",
        "print('median_delta_sec: -0.200  (note)', flush=True)",
        "print('median_lead_sec: 0.200  (note)', flush=True)",
        "print('mean_score: 0.750  (note)', flush=True)",
    ])
    ran = manager.spawn("train", [sys.executable, "-c", score])
    done = manager.wait(ran["id"], 8)
    assert done["status"] == "done"
    assert done["metrics"]["epochs"][0]["loss"] == pytest.approx(1.25)
    assert done["scorecard"]["matched"] == 1
    assert done["scorecard"]["missed"] == 1
    assert done["scorecard"]["false_turns"] == 0
    assert done["scorecard"]["median_lead_sec"] == pytest.approx(0.2)
    assert done["scorecard"]["mean_score"] == pytest.approx(0.75)
    assert (tmp_path / "runs" / ran["id"] / "meta.json").is_file()

    sleeping = manager.spawn("train", [sys.executable, "-c", "import time; time.sleep(30)"])
    stopped = manager.stop(sleeping["id"])
    assert stopped["status"] == "stopped"
    quick = manager.spawn("evaluate", [sys.executable, "-c", "print('ok', flush=True)"])
    assert manager.wait(quick["id"], 8)["status"] == "done"


def test_server_is_loopback_and_writes_a_take(tmp_path: Path):
    import urllib.request

    app = App(tmp_path, tmp_path / "data", tmp_path / "runs")
    server = make_server(0, app)
    assert server.server_address[0] == "127.0.0.1"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urllib.request.urlopen(base + "/") as response:
            page = response.read().decode("utf-8")
        assert "Turn desk" in page
        with urllib.request.urlopen(base + "/api/health") as response:
            health = json.loads(response.read().decode("utf-8"))
        assert health["bind"] == "127.0.0.1"
        wav = tone_wav()
        request = urllib.request.Request(
            base + "/api/takes/song-1/sess-9/parts/1/audio?ext=wav",
            data=wav,
            method="PUT",
            headers={"Content-Type": "application/octet-stream"},
        )
        with urllib.request.urlopen(request) as response:
            uploaded = json.loads(response.read().decode("utf-8"))
        assert uploaded["audio"] == "part-0001.wav"
        body = json.dumps({
            "songId": "song-1",
            "sessionId": "sess-9",
            "title": "HTTP",
            "key": "C",
            "chartKey": "C",
            "capo": 0,
            "recordedAt": "2026-12-08T21:45:00.123Z",
            "part": 1,
            "start": 0,
            "end": 31000,
            "finished": True,
            "source": "import",
            "audioExt": "wav",
            "chords": [{"symbol": "C", "page": 0, "line": 0}],
            "pages": [{"page": 0, "lines": ["C"]}],
            "events": [
                {"t": 700, "type": "manual-correction", "direction": "next", "source": "key", "pageBefore": 0, "pageAfter": 1, "page": 1},
            ],
        }).encode("utf-8")
        request = urllib.request.Request(
            base + "/api/takes/chunk",
            data=body,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request) as response:
            written = json.loads(response.read().decode("utf-8"))
        assert written["finished"] is True
        with urllib.request.urlopen(base + "/api/takes") as response:
            listing = json.loads(response.read().decode("utf-8"))
        assert listing["takes"][0]["taps"] == 1
        assert listing["takes"][0]["source"] == "import"
        loaded = load_take_directory(app.takes.take_dir("song-1", "sess-9"))
        assert loaded is not None
        assert expected_times_ms(loaded["events"]) == [700]
        assert loaded["mode"] == "train"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_trace_a_checkpoint_and_the_live_mic(tmp_path: Path):
    import torch

    from turn.config import load_config
    from turn.export_onnx import export_model
    from turn.model import build_model

    cfg = load_config()
    model = build_model(cfg).eval()
    checkpoint = tmp_path / "tiny.pt"
    torch.save({"model": model.state_dict(), "config": cfg}, checkpoint)
    store = TakeStore(tmp_path / "data")
    store.write_chunk({
        "songId": "song-1",
        "sessionId": "sess-1",
        "title": "Tiny",
        "key": "C",
        "chartKey": "C",
        "capo": 0,
        "part": 1,
        "start": 0,
        "end": 400,
        "finished": True,
        "source": "mic",
        "audioExt": "wav",
        "audioBase64": base64.b64encode(tone_wav()).decode("ascii"),
        "chords": [{"symbol": "C", "page": 0, "line": 0}, {"symbol": "G", "page": 1, "line": 0}],
        "pages": [{"page": 0, "lines": ["C"]}, {"page": 1, "lines": ["G"]}],
        "events": [
            {"t": 250, "type": "manual-correction", "direction": "next", "source": "key", "pageBefore": 0, "pageAfter": 1, "page": 1},
        ],
    })
    record = store.load_record("song-1", "sess-1")
    traced = trace_take(checkpoint, record, "cpu", None)
    assert traced["frames"] > 0
    assert len(traced["probs"]) == traced["frames"]
    assert traced["kind"] == "checkpoint"
    onnx_path = tmp_path / "tiny.onnx"
    export_model(model.cpu(), cfg, onnx_path)
    onnx_traced = trace_take(onnx_path, record, "cpu", None)
    assert onnx_traced["kind"] == "onnx"
    assert onnx_traced["frames"] == traced["frames"]
    desk = LiveDesk()
    silence = base64.b64encode(b"\x00\x00" * 16000).decode("ascii")
    live = desk.push(
        "live-token",
        silence,
        16000,
        0,
        [{"symbol": "C", "page": 0, "line": 0}],
        "C",
        checkpoint,
        True,
        "cpu",
        None,
    )
    assert live["frames"] > 0
    assert "latest" in live
