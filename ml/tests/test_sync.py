"""Sync decides what is new, and delete copies a take to trash before removing it."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from botocore.exceptions import ClientError

from turn.export_data import plan_refresh
from turn.trash import (
    empty_trash_keys,
    is_tombstoned,
    plan_trash,
    restore_plan,
    soft_delete_remote,
    trash_key,
)

SONG = "2ef8a2b4-1111-4222-8333-444444444444"
SESSION = "701fb632-b102-43c1-b1ef-bfcdc3c06555"
STAMP = f"2026-11-28T174055813Z-{SESSION}"
JAM = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
NEW = "11111111-2222-4333-8444-555555555555"
NEW_STAMP = f"2026-11-28T180000000Z-{NEW}"


class MemoryS3:
    def __init__(self, objects: dict[str, bytes]):
        self.objects = dict(objects)
        self.fail_copy = False

    def list_objects_v2(self, Bucket: str, Prefix: str, MaxKeys: int = 1000, ContinuationToken: str | None = None):
        contents = [{"Key": key} for key in sorted(self.objects) if key.startswith(Prefix)]
        return {"Contents": contents, "IsTruncated": False}

    def copy_object(self, Bucket: str, Key: str, CopySource: dict[str, str]):
        if self.fail_copy:
            raise ClientError({"Error": {"Code": "InternalError", "Message": "no"}}, "CopyObject")
        self.objects[Key] = self.objects[CopySource["Key"]]

    def delete_objects(self, Bucket: str, Delete: dict):
        for item in Delete["Objects"]:
            self.objects.pop(item["Key"], None)
        return {"Deleted": Delete["Objects"]}


def _live(folder: str, name: str = "manifest.json") -> str:
    return f"{folder}{name}"


def _write_local(out: Path, song: str, session: str) -> Path:
    directory = out / "takes" / song / session
    directory.mkdir(parents=True)
    (directory / "manifest.json").write_text(json.dumps({
        "songId": song,
        "sessionId": session,
        "mode": "train",
        "key": "C",
        "chunks": [{"part": 1, "start": 0, "end": 40000, "session": "part-0001.json"}],
    }), encoding="utf-8")
    (directory / "part-0001.json").write_text(json.dumps({
        "chunk": 1, "start": 0, "end": 40000, "frames": [],
        "events": [{"t": 1000, "type": "should-turn", "page": 0}],
    }), encoding="utf-8")
    return directory


def test_sync_plan_downloads_only_new_takes(tmp_path: Path):
    jam_folder = f"follow-recordings/{SONG}/{JAM}/{STAMP}/"
    new_folder = f"follow-recordings/{SONG}/{NEW_STAMP}/"
    keys = [
        _live(jam_folder),
        _live(jam_folder, "part-0001.webm"),
        _live(new_folder),
    ]
    _write_local(tmp_path, SONG, SESSION)
    plan = plan_refresh(keys, tmp_path)
    assert plan["download"] == [new_folder]
    assert jam_folder in plan["skip"]


def test_trash_keeps_the_jam_path_and_blocks_the_next_sync(tmp_path: Path):
    folder = f"follow-recordings/{SONG}/{JAM}/{STAMP}/"
    manifest = _live(folder)
    audio = _live(folder, "part-0001.webm")
    assert trash_key(manifest) == f"follow-recordings-trash/{SONG}/{JAM}/{STAMP}/manifest.json"
    client = MemoryS3({manifest: b"{}", audio: b"audio"})
    local = _write_local(tmp_path, SONG, SESSION)
    result = soft_delete_remote(client, "bucket", SONG, SESSION, tmp_path)
    assert result["copied"] == 2
    assert manifest not in client.objects
    assert audio not in client.objects
    assert client.objects[trash_key(manifest)] == b"{}"
    assert client.objects[trash_key(audio)] == b"audio"
    assert local.is_dir()
    assert is_tombstoned(tmp_path, SONG, SESSION)
    plan = plan_refresh([manifest, audio], tmp_path)
    assert plan["download"] == []
    assert plan["skip"] == [folder]


def test_failed_copy_leaves_the_live_objects(tmp_path: Path):
    folder = f"follow-recordings/{SONG}/{STAMP}/"
    manifest = _live(folder)
    client = MemoryS3({manifest: b"{}"})
    client.fail_copy = True
    local = _write_local(tmp_path, SONG, SESSION)
    with pytest.raises(ValueError, match="copy to trash"):
        soft_delete_remote(client, "bucket", SONG, SESSION, tmp_path)
    assert client.objects[manifest] == b"{}"
    assert local.is_dir()
    assert not is_tombstoned(tmp_path, SONG, SESSION)
    assert plan_trash(list(client.objects), SONG, SESSION)["folders"] == [folder]


def test_restore_and_empty_plans_do_not_touch_live_keys():
    trash = f"follow-recordings-trash/{SONG}/{STAMP}/manifest.json"
    live = f"follow-recordings/{SONG}/{STAMP}/manifest.json"
    plan = restore_plan([trash, live], f"follow-recordings-trash/{SONG}/{STAMP}/")
    assert plan == [{"source": trash, "dest": live}]
    assert empty_trash_keys([trash, live]) == [trash]
