import json
import wave
from pathlib import Path

import numpy as np

from turn.audio import decode_audio, log_mel, mel_filterbank
from turn.augment import apply_tempo, augment, pitch_shift_wave
from turn.chart import is_chord_token, parse_chord_sheet, slide_chunk_sizes
from turn.chords import degree_of, degree_sequence, encode_page_context, quality_name, transpose_chart
from turn.config import load_config
from turn.data import build_window, prepare_take, split_takes, synthetic_takes
from turn.export_data import chords_from_payload, import_local, list_denied_message, write_dataset
from turn.labels import soft_labels, soft_window
from turn.manifest import (
    expected_times_ms,
    group_take_folders,
    initial_page,
    load_take_directory,
    page_at,
    song_id_from_key,
)


FIXTURE = Path(__file__).resolve().parents[2] / "web/core/follow-fixtures/synthetic-turn/session.json"


def test_degrees_match_the_oslyn_walk():
    assert degree_of("C", "C") == 0
    assert degree_of("G", "C") == 7
    assert degree_of("Am", "C") == 9
    assert degree_of("F", "C") == 5
    assert degree_of("Bb", "C") == 10
    assert degree_of("F#", "G") == 11
    assert quality_name("m7") == "m7"
    assert quality_name("") == "maj"
    assert quality_name("add9") == "add"
    progression = [
        {"symbol": "C"}, {"symbol": "G"}, {"symbol": "Am"}, {"symbol": "F"},
    ]
    other_key = [
        {"symbol": "G"}, {"symbol": "D"}, {"symbol": "Em"}, {"symbol": "C"},
    ]
    assert degree_sequence(progression, "C") == degree_sequence(other_key, "G")
    assert degree_sequence(progression, "C") == [0, 7, 9, 5]


def test_pitch_shift_keeps_degrees():
    chords = [{"symbol": "C", "page": 0, "line": 0}, {"symbol": "G", "page": 0, "line": 1}]
    shifted, key = transpose_chart(chords, "C", 2)
    assert key == "D"
    assert shifted[0]["symbol"].startswith("D")
    assert degree_sequence(shifted, key) == [0, 7]
    ids, mask = encode_page_context(shifted, key, 0, 16)
    assert ids[0] != 0
    assert mask.sum() >= 3
    assert 2 in ids.tolist()  # page break before the next page


def test_chart_page_tokens_have_a_line_break():
    chords = [
        {"symbol": "C", "page": 0, "line": 0},
        {"symbol": "G", "page": 0, "line": 0},
        {"symbol": "Am", "page": 1, "line": 0},
        {"symbol": "F", "page": 1, "line": 0},
    ]
    ids, mask = encode_page_context(chords, "C", 0, 32)
    tokens = [int(token) for token, keep in zip(ids, mask) if keep]
    assert 1 in tokens
    assert 2 in tokens


def test_slide_chunks_and_sheet_parser():
    assert slide_chunk_sizes(4) == [2, 2]
    assert slide_chunk_sizes(5) == [3, 2]
    assert slide_chunk_sizes(7) == [3, 2, 2]
    assert slide_chunk_sizes(1) == [1]
    for symbol in ("E", "Aadd9", "E/G#", "Bsus", "Esus2", "E2/F#", "C#m", "F#m7", "Bb", "G/B"):
        assert is_chord_token(symbol), symbol
    sheet = "\n".join(["[Verse]", "D    A", "Light of the world", "", "G    D", "Sing hallelujah"])
    chords = parse_chord_sheet(sheet)
    assert [chord["symbol"] for chord in chords] == ["D", "A", "G", "D"]
    assert {chord["page"] for chord in chords} == {0}
    parsed = chords_from_payload({"chordSheet": sheet, "chordSheetKey": "D"})
    assert parsed is not None
    assert parsed[1] == "D"


def test_soft_window_peaks_before_the_tap():
    assert soft_window(-150, 700, 250, 150) > 0.999
    assert soft_window(-700, 700, 250, 150) == 0
    assert soft_window(250, 700, 250, 150) == 0
    assert soft_window(-800, 700, 250, 150) == 0
    assert soft_window(0, 700, 250, 150) < 1
    labels = soft_labels([1000], n_frames=30, hop_ms=100, early_ms=700, late_ms=250, peak_early_ms=150)
    assert labels[0] == 0
    assert labels[8] > 0.9  # 800 ms is 200 ms early; 850 would be the peak, 800 is close
    assert float(labels.max()) > float(labels[10])


def test_expected_taps_follow_the_fixture_rules():
    session = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert expected_times_ms(session["events"]) == [1900]
    assert initial_page(session["events"]) == 0
    assert page_at(session["events"], 1800) == 0
    assert page_at(session["events"], 1900) == 1
    slip = [
        {"t": 900, "type": "manual-correction", "direction": "next", "pageBefore": 0, "pageAfter": 1},
        {"t": 1200, "type": "manual-correction", "direction": "prev", "pageBefore": 1, "pageAfter": 0},
        {"t": 4000, "type": "should-turn", "page": 0},
    ]
    assert expected_times_ms(slip) == [4000]
    doubled = [
        {"t": 1000, "type": "should-turn", "page": 0},
        {"t": 1500, "type": "manual-correction", "direction": "next", "pageBefore": 0, "pageAfter": 1},
    ]
    assert expected_times_ms(doubled) == [1000]


def test_take_folders_and_access_denied_text():
    keys = [
        "follow-recordings/song/stamp-sess/manifest.json",
        "follow-recordings/song/stamp-sess/part-0001.json",
        "follow-recordings/song/jam/stamp-sess/manifest.json",
        "follow-recordings/song/jam/stamp-sess/part-0001.webm",
        "follow-recordings/song/notes.txt",
    ]
    assert group_take_folders(keys) == [
        "follow-recordings/song/jam/stamp-sess/",
        "follow-recordings/song/stamp-sess/",
    ]
    assert song_id_from_key("follow-recordings/song/jam/stamp-sess/", "follow-recordings") == "song"
    message = list_denied_message("the-bucket", "follow-recordings/song/")
    assert "s3:ListBucket" in message
    assert "s3:PutObject" in message
    assert "follow-recordings" in message
    assert "AccessDenied" in message


def test_local_export_writes_audio_and_degrees(tmp_path: Path):
    source = tmp_path / "raw" / "song-1" / "sess-1"
    source.mkdir(parents=True)
    manifest = {
        "version": 1,
        "songId": "song-1",
        "sessionId": "sess-1",
        "title": "Demo",
        "chartKey": "G",
        "key": "E",
        "capo": 2,
        "mode": "train",
        "chords": [
            {"symbol": "E", "page": 0, "line": 0},
            {"symbol": "B", "page": 0, "line": 0},
            {"symbol": "A", "page": 1, "line": 0},
        ],
        "pages": [{"page": 0, "lines": ["E B"]}, {"page": 1, "lines": ["A"]}],
        "chunks": [{"part": 1, "start": 0, "end": 1000, "session": "part-0001.json", "audio": "part-0001.wav"}],
        "finished": True,
    }
    part = {
        "chunk": 1,
        "start": 0,
        "end": 1000,
        "frames": [],
        "events": [
            {"t": 800, "type": "should-turn", "page": 0},
            {"t": 900, "type": "manual-correction", "direction": "next", "pageBefore": 0, "pageAfter": 1, "source": "key"},
        ],
    }
    (source / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (source / "part-0001.json").write_text(json.dumps(part), encoding="utf-8")
    with wave.open(str(source / "part-0001.wav"), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(b"\x00\x10" * 16000)
    out = tmp_path / "data"
    records = import_local(tmp_path / "raw", out, "all", None)
    assert len(records) == 1
    assert records[0]["chart_source"] == "manifest"
    assert records[0]["audio"][0]["path"].endswith("part-0001.wav")
    assert not Path(records[0]["audio"][0]["path"]).is_absolute()
    assert degree_sequence(records[0]["chords"], records[0]["key"]) == [0, 7, 5]
    assert expected_times_ms(records[0]["events"]) == [800]
    write_dataset(records, out)
    saved = json.loads((out / "dataset.jsonl").read_text(encoding="utf-8").strip())
    audio = out / saved["audio"][0]["path"]
    decoded = decode_audio(audio, 16000)
    assert decoded.shape[0] == 16000
    loaded = load_take_directory(source)
    assert loaded is not None
    assert loaded["mode"] == "train"


def test_tempo_and_noise_change_the_slice():
    wave = np.full(8000, 0.1, dtype=np.float32)
    stretched, events = apply_tempo(wave, [{"t": 1000}], 2)
    assert len(stretched) == 4000
    assert events[0]["t"] == 500
    sine = np.sin(np.linspace(0.0, 80.0, 8000, dtype=np.float32))
    shifted = pitch_shift_wave(sine, 4)
    assert len(shifted) == len(sine)
    assert not np.allclose(shifted, sine)
    cfg = {
        "augment": {
            "enabled": True,
            "noise_snr_db": [30, 30],
            "tempo": [2, 2],
            "pitch_semitones": [2, 2],
            "gain_db": [0, 0],
            "tilt_db": [0, 0],
            "highpass_hz": [0, 0],
        }
    }
    out, ev, chords, key = augment(
        wave,
        [{"t": 1000, "type": "should-turn"}],
        [{"symbol": "C", "page": 0, "line": 0}],
        "C",
        cfg,
        np.random.default_rng(0),
        16000,
    )
    assert key == "D"
    assert degree_of(chords[0]["symbol"], key) == 0
    assert ev[0]["t"] == 500
    assert len(out) == 4000


def test_mel_frontend_shape_and_synthetic_label():
    bank = mel_filterbank(16000, 2048, 64, 60, 7600)
    assert bank.shape == (64, 1025)
    assert np.isfinite(bank).all()
    assert (bank.sum(axis=1) > 0).all()
    tone = np.sin(2 * np.pi * 220 * np.arange(16000) / 16000).astype(np.float32)
    mel = log_mel(tone, load_config())
    assert mel.shape == (11, 64)
    assert np.isfinite(mel).all()
    take = synthetic_takes(1, 1)[0]
    prepared = prepare_take(take, load_config(), train=False)
    assert prepared is not None
    assert float(prepared["labels"].max()) > 0.8
    cfg = load_config()
    cfg["augment"]["enabled"] = False
    cfg["window_frames"] = 40
    window = build_window(take, cfg, np.random.default_rng(1), train=False)
    assert window[0].shape == (40, 64)
    assert window[3].shape == (40,)
    assert float(window[3].max()) > 0.5


def test_holdout_is_a_whole_song():
    takes = synthetic_takes(2, 2)
    train, test = split_takes(takes, holdout_song="song-1")
    assert {take["song_id"] for take in test} == {"song-1"}
    assert {take["song_id"] for take in train} == {"song-0"}
    train_auto, test_auto = split_takes(takes, fraction=0.15, seed=1)
    assert train_auto and test_auto
    assert {take["song_id"] for take in test_auto}.isdisjoint({take["song_id"] for take in train_auto})
