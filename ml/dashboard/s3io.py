"""Upload one local take with the caller's AWS profile.

Objects land at ``follow-recordings/<songId>/<recordedAt>-<sessionId>/``, the
same prefix Train me uses when there is no jam id. Credentials stay in the
local AWS profile. Nothing here is a key, and nothing here creates a bucket.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

UPLOAD_NAME = re.compile(r"^(manifest\.json|part-\d{4}\.(json|webm|wav|flac|ogg|mp3|m4a))$")

CONTENT_TYPES = {
    ".json": "application/json",
    ".webm": "audio/webm",
    ".wav": "audio/wav",
    ".flac": "audio/flac",
    ".ogg": "audio/ogg",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
}


def upload_prefix(song_id: str, session_id: str, recorded_at: str) -> str:
    stamp = recorded_at.replace(":", "").replace(".", "")
    return f"follow-recordings/{song_id}/{stamp}-{session_id}/"


def upload_take(
    directory: Path,
    bucket: str,
    profile: str,
    region: str,
    song_id: str,
    session_id: str,
    recorded_at: str,
) -> dict[str, Any]:
    if not bucket.strip():
        raise ValueError("Set a bucket name or OSLYN_BUCKET.")
    if not recorded_at:
        raise ValueError("This take has no recordedAt timestamp.")
    from botocore.exceptions import ClientError, NoCredentialsError, ProfileNotFound

    from turn.export_data import _client

    try:
        client = _client(profile, region or "us-east-1")
    except SystemExit as exc:
        raise ValueError(str(exc)) from exc
    except (ProfileNotFound, NoCredentialsError) as exc:
        raise ValueError("No AWS credentials for that profile. Run aws configure, then try again.") from exc
    prefix = upload_prefix(song_id, session_id, recorded_at)
    keys: list[str] = []
    for path in sorted(directory.iterdir()):
        if not path.is_file() or not UPLOAD_NAME.fullmatch(path.name):
            continue
        content_type = CONTENT_TYPES.get(path.suffix.lower(), "application/octet-stream")
        key = prefix + path.name
        try:
            client.put_object(Bucket=bucket, Key=key, Body=path.read_bytes(), ContentType=content_type)
        except NoCredentialsError as exc:
            raise ValueError("No AWS credentials for that profile. Run aws configure, then try again.") from exc
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            raise ValueError(f"S3 upload failed ({code or 'error'}). The local take was not changed.") from exc
        keys.append(key)
    if not keys:
        raise ValueError("This take has no manifest to upload.")
    return {"prefix": prefix, "keys": keys, "bucket": bucket}
