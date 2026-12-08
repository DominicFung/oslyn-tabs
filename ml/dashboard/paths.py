"""Ids and paths the dashboard is willing to touch.

Song and session ids use the same character set as a take folder name, so a
directory never has to be sanitized into a different string. That keeps
``data/takes/<songId>/<sessionId>/`` stable for ``turn.manifest``.
"""

from __future__ import annotations

import re
from pathlib import Path

SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
RECORDED_AT = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,9})?Z$")
AUDIO_EXT = {"webm", "wav", "flac", "ogg", "mp3", "m4a"}


def require_id(value: object, label: str) -> str:
    text = str(value or "").strip()
    if not SAFE_ID.fullmatch(text):
        raise ValueError(f"{label} must be letters, numbers, dots, dashes, or underscores.")
    if text in {".", ".."}:
        raise ValueError(f"{label} is not a usable id.")
    return text


def require_recorded_at(value: object) -> str:
    text = str(value or "").strip()
    if not RECORDED_AT.fullmatch(text):
        raise ValueError("recordedAt must be a UTC timestamp like 2026-12-08T21:45:00.123Z.")
    return text


def audio_ext(value: object) -> str:
    text = str(value or "").strip().lower().lstrip(".")
    if text not in AUDIO_EXT:
        raise ValueError("Audio must be webm, wav, flac, ogg, mp3, or m4a.")
    return text


def part_number(value: object) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("Part number must be an integer.") from exc
    if number < 1 or number > 999:
        raise ValueError("Part number must be from 1 to 999.")
    return number


def part_names(part: int, ext: str = "webm") -> dict[str, str]:
    label = f"{part:04d}"
    return {"audio": f"part-{label}.{ext}", "json": f"part-{label}.json"}


def under_root(root: Path, path: Path) -> Path:
    resolved = path.resolve()
    base = root.resolve()
    if resolved != base and base not in resolved.parents:
        raise ValueError("That path is outside the training folder.")
    return resolved


def relative_under(root: Path, raw: str) -> Path:
    text = str(raw or "").strip()
    if not text or text.startswith("/") or "\\" in text:
        raise ValueError("Use a path inside the ml folder.")
    parts = Path(text).parts
    if ".." in parts:
        raise ValueError("Use a path inside the ml folder.")
    return under_root(root, root / text)
