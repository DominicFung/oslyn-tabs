"""Soft-delete a take: copy it to trash in S3, then drop the live objects.

Nothing here creates a bucket or changes IAM. The local AWS profile does the
copy and the delete. A tombstone under the dataset directory stops a later
sync from downloading that session again. Files are removed locally only after
the S3 delete succeeds.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from turn.export_data import (
    AccessDenied,
    list_denied_message,
    list_keys,
    session_id_from_leaf,
    song_id_from_key,
    take_leaf,
)
from turn.manifest import group_take_folders

TRASH_ROOT = "follow-recordings-trash"
TOMBSTONE = "deleted-takes.json"


def trash_key(source_key: str, root: str = "follow-recordings") -> str:
    """``follow-recordings/a/b`` becomes ``follow-recordings-trash/a/b``."""
    prefix = root.strip("/") + "/"
    if not source_key.startswith(prefix):
        raise ValueError(f"{source_key} is not under {prefix}")
    return f"{TRASH_ROOT}/{source_key[len(prefix):]}"


def session_from_live_key(key: str) -> tuple[str, str] | None:
    """Song id and session id from a live object key, when the folder name has them."""
    parts = [part for part in key.split("/") if part]
    if len(parts) < 3 or parts[0] != "follow-recordings":
        return None
    leaf = parts[-2]
    session_id = session_id_from_leaf(leaf) or leaf
    if not session_id:
        return None
    return parts[1], session_id


def live_key_from_trash(trash_key_name: str) -> str:
    prefix = TRASH_ROOT + "/"
    if not trash_key_name.startswith(prefix):
        raise ValueError(f"{trash_key_name} is not in {TRASH_ROOT}/")
    return f"follow-recordings/{trash_key_name[len(prefix):]}"


def folders_for_session(
    keys: list[str],
    song_id: str,
    session_id: str,
    root: str = "follow-recordings",
) -> list[str]:
    """Take folders for this session, including ``song/jam/stamp-session``."""
    matched: list[str] = []
    for folder in group_take_folders(keys):
        if song_id_from_key(folder, root.strip("/")) != song_id:
            continue
        leaf = take_leaf(folder)
        if leaf == session_id or session_id_from_leaf(leaf) == session_id:
            matched.append(folder)
    return matched


def objects_under(keys: list[str], folder: str) -> list[str]:
    prefix = folder if folder.endswith("/") else f"{folder}/"
    return [key for key in keys if key.startswith(prefix) and not key.endswith("/")]


def plan_trash(
    keys: list[str],
    song_id: str,
    session_id: str,
    root: str = "follow-recordings",
) -> dict[str, Any]:
    """Copies to make and live keys to delete. Does not talk to S3 or disk."""
    folders = folders_for_session(keys, song_id, session_id, root)
    copies: list[dict[str, str]] = []
    sources: list[str] = []
    for folder in folders:
        for key in objects_under(keys, folder):
            sources.append(key)
            copies.append({"source": key, "dest": trash_key(key, root)})
    return {"folders": folders, "copies": copies, "sources": sources}


def tombstone_path(out: Path) -> Path:
    return out / TOMBSTONE


def load_tombstones(out: Path) -> list[dict[str, Any]]:
    path = tombstone_path(out)
    if not path.is_file():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    rows = payload.get("takes") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def is_tombstoned(out: Path, song_id: str, session_id: str) -> bool:
    for row in load_tombstones(out):
        if str(row.get("songId") or "") == song_id and str(row.get("sessionId") or "") == session_id:
            return True
    return False


def record_tombstone(
    out: Path,
    song_id: str,
    session_id: str,
    folders: list[str],
    trash_prefixes: list[str],
) -> None:
    rows = [
        row for row in load_tombstones(out)
        if not (str(row.get("songId") or "") == song_id and str(row.get("sessionId") or "") == session_id)
    ]
    rows.append({
        "songId": song_id,
        "sessionId": session_id,
        "folders": folders,
        "trashPrefixes": trash_prefixes,
        "deletedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
    })
    path = tombstone_path(out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"takes": rows}, indent=2) + "\n", encoding="utf-8")


def forget_tombstone(out: Path, song_id: str, session_id: str) -> None:
    rows = [
        row for row in load_tombstones(out)
        if not (str(row.get("songId") or "") == song_id and str(row.get("sessionId") or "") == session_id)
    ]
    path = tombstone_path(out)
    if not rows:
        if path.is_file():
            path.unlink()
        return
    path.write_text(json.dumps({"takes": rows}, indent=2) + "\n", encoding="utf-8")


def _delete_keys(client: Any, bucket: str, keys: list[str]) -> None:
    from botocore.exceptions import ClientError

    for start in range(0, len(keys), 1000):
        chunk = keys[start:start + 1000]
        try:
            client.delete_objects(Bucket=bucket, Delete={"Objects": [{"Key": key} for key in chunk], "Quiet": True})
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            raise ValueError(f"S3 delete failed ({code or 'error'}). The local take was not removed.") from exc


def _copy_keys(client: Any, bucket: str, copies: list[dict[str, str]]) -> None:
    from botocore.exceptions import ClientError

    for item in copies:
        try:
            client.copy_object(
                Bucket=bucket,
                Key=item["dest"],
                CopySource={"Bucket": bucket, "Key": item["source"]},
            )
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            raise ValueError(
                f"S3 copy to trash failed ({code or 'error'}). Nothing was deleted."
            ) from exc


def soft_delete_remote(
    client: Any,
    bucket: str,
    song_id: str,
    session_id: str,
    out: Path,
    root: str = "follow-recordings",
) -> dict[str, Any]:
    """Copy the take to trash and delete the live objects. Does not touch local files.

    On failure the live objects and the local take are left as they were.
    A successful call writes the tombstone before the caller removes local files.
    """
    prefix = f"{root.strip('/')}/{song_id}/"
    try:
        keys = list_keys(client, bucket, prefix)
    except AccessDenied:
        raise ValueError(list_denied_message(bucket, prefix)) from None
    plan = plan_trash(keys, song_id, session_id, root)
    _copy_keys(client, bucket, plan["copies"])
    if plan["sources"]:
        _delete_keys(client, bucket, plan["sources"])
    trash_prefixes = sorted({item["dest"].rsplit("/", 1)[0] + "/" for item in plan["copies"]})
    record_tombstone(out, song_id, session_id, plan["folders"], trash_prefixes)
    return {
        "folders": plan["folders"],
        "copied": len(plan["copies"]),
        "trashPrefixes": trash_prefixes,
    }


def restore_plan(keys: list[str], trash_prefix: str) -> list[dict[str, str]]:
    prefix = trash_prefix if trash_prefix.endswith("/") else f"{trash_prefix}/"
    if not prefix.startswith(TRASH_ROOT + "/"):
        raise ValueError(f"Trash prefix must start with {TRASH_ROOT}/")
    return [
        {"source": key, "dest": live_key_from_trash(key)}
        for key in keys
        if key.startswith(prefix) and not key.endswith("/")
    ]


def empty_trash_keys(keys: list[str]) -> list[str]:
    prefix = TRASH_ROOT + "/"
    return [key for key in keys if key.startswith(prefix) and not key.endswith("/")]
