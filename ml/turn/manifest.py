"""Take manifests, expected taps, and the page the musician was on.

Event ``t`` values are milliseconds from the start of the take
(``performance.now() - startedAt`` in ``chunkTake.ts``). A part's webm starts
at ``chunk.start`` on that same clock. ``should-turn`` (the Space mark) does
not move the page. A manual next undone by a prev within 3 seconds is a slip.
An automatic turn undone within 8 seconds is not an expected turn. Those
windows match ``web/core/follow.ts``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

MATCH_WINDOW_MS = 5000
EARLY_REJECT_MS = 8000
DEDUPE_MS = 4000
SLIP_MS = 3000


def load_json(path: Path) -> Any:
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def _undone_within(events: list[dict[str, Any]], event: dict[str, Any], window_ms: int) -> bool:
    later = [
        other for other in events
        if other.get("t", 0) > event.get("t", 0)
        and other.get("type") in ("manual-correction", "auto-turn")
    ]
    if not later:
        return False
    nxt = min(later, key=lambda other: other.get("t", 0))
    return (
        nxt.get("type") == "manual-correction"
        and nxt.get("direction") == "prev"
        and nxt.get("t", 0) - event.get("t", 0) <= window_ms
    )


def expected_marks(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Taps the scorecard treats as real forward turns. Order is kept."""
    raw: list[dict[str, Any]] = []
    for event in events:
        kind = event.get("type")
        if kind == "should-turn":
            raw.append(event)
        elif kind == "manual-correction" and event.get("direction") == "next" and not _undone_within(events, event, SLIP_MS):
            raw.append(event)
        elif kind == "auto-turn" and not _undone_within(events, event, EARLY_REJECT_MS):
            raw.append(event)
    kept: list[dict[str, Any]] = []
    for event in raw:
        prev = kept[-1] if kept else None
        auto_pair = bool(
            prev
            and (prev.get("type") == "auto-turn" or event.get("type") == "auto-turn")
            and event.get("t", 0) >= prev.get("t", 0)
            and event.get("t", 0) - prev.get("t", 0) <= DEDUPE_MS
        )
        same_page = (
            event.get("pageBefore") is None
            or prev is None
            or prev.get("page") is None
            or event.get("pageBefore") == prev.get("page")
        )
        duplicate = auto_pair or bool(
            prev
            and prev.get("type") == "should-turn"
            and event.get("type") == "manual-correction"
            and event.get("direction") == "next"
            and event.get("t", 0) >= prev.get("t", 0)
            and event.get("t", 0) - prev.get("t", 0) <= DEDUPE_MS
            and same_page
        )
        if duplicate:
            continue
        kept.append(event)
    return kept


def expected_times_ms(events: list[dict[str, Any]]) -> list[float]:
    return [float(event.get("t", 0)) for event in expected_marks(events)]


def initial_page(events: list[dict[str, Any]]) -> int:
    first = next((event for event in events if event.get("type") != "should-turn"), None)
    if first is None:
        return 0
    if first.get("pageBefore") is not None:
        return int(first["pageBefore"])
    if first.get("type") == "auto-turn" and first.get("page") is not None:
        return max(0, int(first["page"]) - 1)
    return 0


def page_after_event(event: dict[str, Any]) -> int | None:
    if event.get("type") == "should-turn":
        return None
    if event.get("type") not in ("manual-correction", "page-change", "auto-turn"):
        return None
    if event.get("pageAfter") is not None:
        return int(event["pageAfter"])
    if event.get("page") is not None:
        return int(event["page"])
    return None


def page_at(events: list[dict[str, Any]], time_ms: float) -> int:
    page = initial_page(events)
    for event in events:
        if float(event.get("t", 0)) > time_ms:
            break
        updated = page_after_event(event)
        if updated is not None:
            page = updated
    return page


def frame_pages(events: list[dict[str, Any]], n_frames: int, hop_ms: float) -> list[int]:
    ordered = sorted(events, key=lambda event: float(event.get("t", 0)))
    return [page_at(ordered, index * hop_ms) for index in range(n_frames)]


def song_id_from_key(key: str, root: str = "follow-recordings") -> str:
    parts = [part for part in key.split("/") if part]
    if root in parts:
        index = parts.index(root)
        if index + 1 < len(parts):
            return parts[index + 1]
    return parts[0] if parts else ""


def group_take_folders(keys: list[str]) -> list[str]:
    """Directories that contain ``manifest.json`` or ``session.json``."""
    folders: dict[str, set[str]] = {}
    for key in keys:
        if not key or key.endswith("/"):
            continue
        folder, _, name = key.rpartition("/")
        folder = f"{folder}/" if folder else ""
        folders.setdefault(folder, set()).add(name)
    takes = [
        folder for folder, names in folders.items()
        if "manifest.json" in names or "session.json" in names
    ]
    return sorted(takes)


def _audio_entry(directory: Path, name: str | None, start_ms: float) -> dict[str, Any] | None:
    if not name:
        return None
    path = directory / name
    if not path.is_file():
        return None
    return {"path": str(path), "start_ms": float(start_ms)}


def _duration_ms(events: list[dict[str, Any]], chunks: list[dict[str, Any]], frames: list[dict[str, Any]] | None = None) -> int:
    times = [float(event.get("t", 0)) for event in events]
    times += [float(chunk.get("end", 0)) for chunk in chunks]
    if frames:
        times += [float(frame.get("t", 0)) for frame in frames]
    return int(max(times) if times else 0)


def record_from_parts(
    manifest: dict[str, Any],
    parts: list[dict[str, Any]],
    directory: Path | None = None,
) -> dict[str, Any]:
    by_chunk: dict[int, dict[str, Any]] = {}
    for part in parts:
        by_chunk[int(part.get("chunk", 0))] = part
    ordered = [by_chunk[index] for index in sorted(by_chunk)]
    events: list[dict[str, Any]] = []
    for part in ordered:
        events.extend(part.get("events") or [])
    events.sort(key=lambda event: float(event.get("t", 0)))
    chunks = list(manifest.get("chunks") or [])
    audio: list[dict[str, Any]] = []
    if directory is not None:
        for chunk in chunks:
            name = chunk.get("audio")
            start = float(chunk.get("start", 0))
            entry = _audio_entry(directory, name, start)
            if entry:
                audio.append(entry)
    song_id = str(manifest.get("songId") or "")
    session_id = str(manifest.get("sessionId") or directory.name if directory else "")
    return {
        "id": f"{song_id}/{session_id}",
        "song_id": song_id,
        "session_id": session_id,
        "title": manifest.get("title") or "",
        "key": manifest.get("key") or manifest.get("chartKey") or "C",
        "chart_key": manifest.get("chartKey") or manifest.get("key") or "C",
        "capo": manifest.get("capo"),
        "mode": manifest.get("mode") or "follow",
        "duration_ms": _duration_ms(events, chunks),
        "events": events,
        "chords": list(manifest.get("chords") or []),
        "audio": audio,
        "chart_source": "manifest" if manifest.get("chords") else "missing",
        "finished": bool(manifest.get("finished")),
        "directory": str(directory) if directory is not None else "",
    }


def record_from_session(session: dict[str, Any], directory: Path | None = None) -> dict[str, Any]:
    events = sorted(session.get("events") or [], key=lambda event: float(event.get("t", 0)))
    audio: list[dict[str, Any]] = []
    if directory is not None:
        for name in ("audio.webm", "audio.wav", "audio.flac"):
            entry = _audio_entry(directory, name, 0)
            if entry:
                audio.append(entry)
                break
    song_id = str(session.get("songId") or "")
    session_id = str(session.get("sessionId") or (directory.name if directory else "session"))
    return {
        "id": f"{song_id}/{session_id}",
        "song_id": song_id,
        "session_id": session_id,
        "title": session.get("title") or "",
        "key": session.get("key") or session.get("chartKey") or "C",
        "chart_key": session.get("chartKey") or session.get("key") or "C",
        "capo": session.get("capo"),
        "mode": session.get("mode") or "follow",
        "duration_ms": _duration_ms(events, [], session.get("frames") or []),
        "events": events,
        "chords": list(session.get("chords") or []),
        "audio": audio,
        "chart_source": "manifest" if session.get("chords") else "missing",
        "finished": True,
        "directory": str(directory) if directory is not None else "",
    }


def load_take_directory(directory: Path) -> dict[str, Any] | None:
    manifest_path = directory / "manifest.json"
    session_path = directory / "session.json"
    if manifest_path.is_file():
        manifest = load_json(manifest_path)
        parts: list[dict[str, Any]] = []
        names = [chunk.get("session") for chunk in manifest.get("chunks") or []]
        if not any(names):
            names = sorted(path.name for path in directory.glob("part-*.json"))
        for name in names:
            if not name:
                continue
            path = directory / str(name)
            if path.is_file():
                parts.append(load_json(path))
        if not parts and session_path.is_file():
            return record_from_session(load_json(session_path), directory)
        return record_from_parts(manifest, parts, directory)
    if session_path.is_file():
        return record_from_session(load_json(session_path), directory)
    return None


def iter_take_records(root: Path) -> list[dict[str, Any]]:
    """Every take directory under ``root``, including two folders for one session."""
    found: list[dict[str, Any]] = []
    seen: set[Path] = set()
    candidates = [root]
    candidates.extend(path.parent for path in root.rglob("manifest.json"))
    candidates.extend(path.parent for path in root.rglob("session.json"))
    for directory in candidates:
        resolved = directory.resolve()
        if resolved in seen or not resolved.is_dir():
            continue
        seen.add(resolved)
        record = load_take_directory(resolved)
        if record is not None:
            found.append(record)
    found.sort(key=lambda record: (record["id"], str(record.get("directory") or "")))
    return found


def take_richness(record: dict[str, Any]) -> tuple[int, int, int, int]:
    """More audio, then more part files, then more events. A ``<sessionId>`` folder wins a tie."""
    directory = Path(str(record.get("directory") or ""))
    n_audio = len(record.get("audio") or [])
    n_parts = 0
    if directory.is_dir():
        n_parts = sum(1 for path in directory.glob("part-*.json") if path.is_file())
    session_id = str(record.get("session_id") or "")
    canonical = int(bool(session_id) and directory.name == session_id)
    return (n_audio, n_parts, len(record.get("events") or []), canonical)


def dedupe_takes(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One record per song id and session id. The richer copy is kept. Nothing is deleted."""
    best: dict[tuple[str, str], dict[str, Any]] = {}
    extras: list[dict[str, Any]] = []
    for record in records:
        song_id = str(record.get("song_id") or "")
        session_id = str(record.get("session_id") or "")
        if not song_id or not session_id:
            extras.append(record)
            continue
        key = (song_id, session_id)
        current = best.get(key)
        if current is None or take_richness(record) > take_richness(current):
            best[key] = record
    chosen = extras + list(best.values())
    chosen.sort(key=lambda record: str(record.get("id") or ""))
    return chosen


def discover_takes(root: Path) -> list[dict[str, Any]]:
    """Take directories under ``root``. Two folders for one session count once."""
    return dedupe_takes(iter_take_records(root))
