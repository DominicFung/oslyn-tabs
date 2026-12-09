"""Short and tapless recordings stay on disk and out of training."""

from __future__ import annotations

import json
from pathlib import Path

from dashboard.takes import TakeStore
from turn.eligibility import format_skips, prepare_recorded_takes, select_takes
from turn.export_data import write_dataset


def _take(name: str, duration_ms: int, taps: int) -> dict:
    events = [
        {"t": 1000 + index * 1000, "type": "should-turn", "page": 0}
        for index in range(taps)
    ]
    return {
        "id": f"song/{name}",
        "song_id": "song",
        "session_id": name,
        "duration_ms": duration_ms,
        "events": events,
        "audio": [],
    }


def test_filter_reasons_and_log_line():
    cfg = {"min_taps": 1, "min_duration_s": 30}
    long = _take("long", 40_000, 1)
    short = _take("short", 5_000, 1)
    tapless = _take("tapless", 40_000, 0)
    both = _take("both", 1_000, 0)
    kept, skipped = select_takes([long, short, tapless, both], cfg)
    assert [take["id"] for take in kept] == ["song/long"]
    reasons = {take["id"]: why for take, why in skipped}
    assert reasons["song/short"] == ["too short"]
    assert reasons["song/tapless"] == ["no taps"]
    assert reasons["song/both"] == ["no taps", "too short"]
    text = format_skips(skipped)
    assert text == "skipped 3 takes: 2 no taps, 2 too short"
    assert format_skips([]) == "skipped 0 takes"


def test_prepare_prints_the_skip_line(capsys):
    cfg = {"min_taps": 1, "min_duration_s": 30}
    kept = prepare_recorded_takes([_take("long", 40_000, 2), _take("short", 1_000, 0)], cfg)
    assert [take["session_id"] for take in kept] == ["long"]
    assert "skipped 1 take: 1 no taps, 1 too short" in capsys.readouterr().out


def test_dataset_index_omits_them_without_deleting_files(tmp_path: Path):
    audio = tmp_path / "takes" / "song" / "short" / "part-0001.wav"
    audio.parent.mkdir(parents=True)
    audio.write_bytes(b"keep-me")
    records = [
        _take("long", 40_000, 1),
        {**_take("short", 2_000, 0), "audio": [{"path": "takes/song/short/part-0001.wav", "start_ms": 0}]},
    ]
    write_dataset(records, tmp_path, {"min_taps": 1, "min_duration_s": 30})
    lines = [json.loads(line) for line in (tmp_path / "dataset.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    assert [row["id"] for row in lines] == ["song/long"]
    assert audio.read_bytes() == b"keep-me"


def test_library_hides_short_takes_and_their_songs(tmp_path: Path):
    store = TakeStore(tmp_path / "data")

    def write(song: str, session: str, end: int, events: list) -> None:
        directory = tmp_path / "data" / "takes" / song / session
        directory.mkdir(parents=True)
        (directory / "part-0001.json").write_text(json.dumps({
            "chunk": 1, "start": 0, "end": end, "frames": [], "events": events,
        }), encoding="utf-8")
        (directory / "manifest.json").write_text(json.dumps({
            "version": 1,
            "songId": song,
            "sessionId": session,
            "title": song,
            "key": "C",
            "mode": "train",
            "chunks": [{"part": 1, "start": 0, "end": end, "session": "part-0001.json"}],
            "finished": True,
        }), encoding="utf-8")

    tap = [{"t": 1000, "type": "should-turn", "page": 0}]
    write("song-long", "sess-ok", 40_000, tap)
    write("song-long", "sess-short", 4_000, tap)
    write("song-only-short", "sess-empty", 50_000, [])
    rows, hidden = store.list_takes()
    assert hidden == 2
    assert [row["id"] for row in rows] == ["song-long/sess-ok"]
    assert [song["songId"] for song in store.list_songs()] == ["song-long"]
    assert (tmp_path / "data" / "takes" / "song-only-short" / "sess-empty" / "manifest.json").is_file()
    assert store.publish() == 1
    saved = (tmp_path / "data" / "dataset.jsonl").read_text(encoding="utf-8")
    assert "sess-ok" in saved
    assert "sess-short" not in saved
    assert "sess-empty" not in saved
