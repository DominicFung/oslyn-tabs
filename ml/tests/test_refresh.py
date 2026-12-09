"""Refresh lists every song in the bucket and skips takes already on disk."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dashboard.runs import build_argv, clean_options
from turn.export_data import (
    AccessDenied,
    download_s3,
    list_denied_message,
    local_take_dir,
    plan_refresh,
    refresh_s3,
)


KEYS = [
    "follow-recordings/",
    "follow-recordings/song-a/stamp-1/manifest.json",
    "follow-recordings/song-a/stamp-1/part-0001.webm",
    "follow-recordings/song-b/jam-id/stamp-2/manifest.json",
    "follow-recordings/song-new/stamp-3/session.json",
    "other-prefix/song-x/manifest.json",
]


def test_plan_refresh_discovers_songs_and_skips_local_takes(tmp_path: Path):
    present = local_take_dir(tmp_path, "follow-recordings/song-a/stamp-1/", "follow-recordings")
    present.mkdir(parents=True)
    (present / "manifest.json").write_text("{}\n", encoding="utf-8")
    jam = local_take_dir(tmp_path, "follow-recordings/song-b/jam-id/stamp-2/", "follow-recordings")
    jam.mkdir(parents=True)
    (jam / "session.json").write_text("{}\n", encoding="utf-8")
    extra = tmp_path / "takes" / "only-local" / "sess"
    extra.mkdir(parents=True)
    (extra / "manifest.json").write_text('{"songId": "only-local"}\n', encoding="utf-8")

    plan = plan_refresh(KEYS, tmp_path)

    assert plan["songs"] == ["song-a", "song-b", "song-new"]
    assert plan["remote"] == 3
    assert plan["skip"] == [
        "follow-recordings/song-a/stamp-1/",
        "follow-recordings/song-b/jam-id/stamp-2/",
    ]
    assert plan["download"] == ["follow-recordings/song-new/stamp-3/"]
    assert (extra / "manifest.json").is_file()
    assert (present / "manifest.json").is_file()


def test_refresh_asks_only_for_missing_takes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    present = local_take_dir(tmp_path, "follow-recordings/song-a/stamp-1/", "follow-recordings")
    present.mkdir(parents=True)
    (present / "manifest.json").write_text('{"songId": "song-a"}\n', encoding="utf-8")
    extra = tmp_path / "takes" / "only-local" / "sess"
    extra.mkdir(parents=True)
    (extra / "manifest.json").write_text("{}\n", encoding="utf-8")
    seen: dict[str, object] = {}

    monkeypatch.setattr("turn.export_data._client", lambda *_args, **_kwargs: object())
    monkeypatch.setattr("turn.export_data.list_keys", lambda *_args, **_kwargs: KEYS)

    def fake_download(song_ids, prefixes, *_args, **kwargs):
        seen["song_ids"] = list(song_ids)
        seen["prefixes"] = list(prefixes)
        seen["skip_existing"] = kwargs["skip_existing"]
        seen["keep_other_modes"] = kwargs["keep_other_modes"]
        return [{"id": "song-new/stamp-3"}]

    monkeypatch.setattr("turn.export_data.download_s3", fake_download)
    records = refresh_s3("the-bucket", "a1", "us-east-1", "follow-recordings", tmp_path, "train", None)

    assert seen["song_ids"] == []
    assert seen["prefixes"] == [
        "follow-recordings/song-b/jam-id/stamp-2/",
        "follow-recordings/song-new/stamp-3/",
    ]
    assert seen["skip_existing"] is True
    assert seen["keep_other_modes"] is False
    assert records == [{"id": "song-new/stamp-3"}]
    assert (present / "manifest.json").read_text(encoding="utf-8").startswith("{")
    assert (extra / "manifest.json").is_file()


def test_refresh_access_denied_names_list_bucket(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("turn.export_data._client", lambda *_args, **_kwargs: object())

    def denied(*_args, **_kwargs):
        raise AccessDenied(list_denied_message("the-bucket", "follow-recordings/"))

    monkeypatch.setattr("turn.export_data.list_keys", denied)
    with pytest.raises(SystemExit) as caught:
        refresh_s3("the-bucket", "a1", "us-east-1", "follow-recordings", tmp_path, "all", None)
    message = caught.value.code
    assert isinstance(message, str)
    assert "s3:ListBucket" in message
    assert "AccessDenied" in message
    assert "the-bucket" in message
    assert "follow-recordings/" in message


def test_refresh_mode_does_not_write_the_other_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    bodies = {
        "follow-recordings/song/follow-take/manifest.json": json.dumps({
            "songId": "song",
            "sessionId": "follow-take",
            "mode": "follow",
            "key": "C",
            "chunks": [],
        }).encode(),
        "follow-recordings/song/train-take/manifest.json": json.dumps({
            "version": 1,
            "songId": "song",
            "sessionId": "train-take",
            "mode": "train",
            "key": "C",
            "chunks": [],
            "chords": [],
            "finished": True,
        }).encode(),
    }

    def read(key: str):
        return bodies.get(key)

    monkeypatch.setattr("turn.export_data._client", lambda *_args, **_kwargs: object())
    monkeypatch.setattr("turn.export_data._getter", lambda *_args, **_kwargs: read)
    records = download_s3(
        [],
        ["follow-recordings/song/follow-take/", "follow-recordings/song/train-take/"],
        "the-bucket",
        "",
        "us-east-1",
        "follow-recordings",
        tmp_path,
        "train",
        None,
        keep_other_modes=False,
    )
    assert [record["id"] for record in records] == ["song/train-take"]
    assert not (tmp_path / "takes" / "song" / "follow-take").exists()
    assert (tmp_path / "takes" / "song" / "train-take" / "manifest.json").is_file()


def test_refresh_command_lists_the_bucket_without_song_ids(tmp_path: Path):
    options = clean_options(
        "refresh_s3",
        {"bucket": "the-bucket", "profile": "a1", "region": "us-east-1", "mode": "train"},
        tmp_path,
    )
    argv = build_argv("refresh_s3", options, tmp_path / "run", python="python")
    assert argv[1:4] == ["-m", "turn.export_data", "--refresh"]
    assert "--song-id" not in argv
    assert argv[argv.index("--bucket") + 1] == "the-bucket"
    assert argv[argv.index("--profile") + 1] == "a1"
    assert argv[argv.index("--mode") + 1] == "train"
    export = build_argv(
        "export_s3",
        {"songIds": ["song-1"], "bucket": "the-bucket", "profile": "a1", "region": "us-east-1", "mode": "all", "data": "data"},
        tmp_path / "run",
        python="python",
    )
    assert "--refresh" not in export
    assert export[export.index("--song-id") + 1] == "song-1"
