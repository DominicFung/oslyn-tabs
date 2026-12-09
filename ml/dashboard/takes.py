"""Write Train me takes and keep ``data/dataset.jsonl`` in step with them.

A take on disk is ``manifest.json``, ``part-NNNN.json``, and ``part-NNNN.webm``
(or wav, for a file imported on this machine). That is the layout
``turn.manifest.load_take_directory`` and ``turn.export_data`` already read.
Tags and exclusions live beside the takes, not inside the manifest, so a
folder uploaded to S3 is still a normal follow-recording.
"""

from __future__ import annotations

import base64
import json
import shutil
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from turn.eligibility import skip_reasons
from turn.export_data import import_local
from turn.manifest import discover_takes, expected_times_ms, load_take_directory, take_richness

from dashboard.charts import build_chart, transpose_pages
from dashboard.paths import audio_ext, part_names, part_number, require_id, require_recorded_at
from turn.chords import semitones_between, transpose_chart

EVENT_TYPES = {"auto-turn", "page-change", "should-turn", "manual-correction"}
SOURCES = {"key", "button", "voice", "remote"}
DIRECTIONS = {"prev", "next"}
TAKE_SOURCES = {"mic", "import", "s3"}


def _now_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _atomic_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


def _atomic_bytes(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_bytes(payload)
    temporary.replace(path)


def _int_field(event: dict[str, Any], key: str) -> int | None:
    value = event.get(key)
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    return None


def clean_events(events: object) -> list[dict[str, Any]]:
    if events is None:
        return []
    if not isinstance(events, list):
        raise ValueError("Events must be a list.")
    if len(events) > 8000:
        raise ValueError("Too many events in one part.")
    cleaned: list[dict[str, Any]] = []
    for event in events:
        if not isinstance(event, dict):
            raise ValueError("Each event must be an object.")
        kind = event.get("type")
        if kind not in EVENT_TYPES:
            raise ValueError("Event type is not a take mark.")
        raw_t = event.get("t")
        if isinstance(raw_t, bool) or not isinstance(raw_t, (int, float)):
            raise ValueError("Event t must be milliseconds from the start of the take.")
        item: dict[str, Any] = {"t": int(round(float(raw_t))), "type": kind}
        direction = event.get("direction")
        if direction is not None:
            if direction not in DIRECTIONS:
                raise ValueError("Direction must be next or prev.")
            item["direction"] = direction
        source = event.get("source")
        if source is not None:
            if source not in SOURCES:
                raise ValueError("Event source is not one the recorder uses.")
            item["source"] = source
        for key in ("page", "pageBefore", "pageAfter"):
            number = _int_field(event, key)
            if number is not None:
                item[key] = number
        for key in ("receivedAt", "sentAt"):
            number = _int_field(event, key)
            if number is not None:
                item[key] = number
        user = event.get("userId")
        if isinstance(user, str) and user.strip():
            item["userId"] = user.strip()[:80]
        estimated = event.get("estimated")
        if isinstance(estimated, dict):
            item["estimated"] = {
                key: estimated[key]
                for key in ("index", "line", "page", "matched", "confidence")
                if key in estimated
            }
        cleaned.append(item)
    cleaned.sort(key=lambda event: int(event["t"]))
    return cleaned


def clean_chords(chords: object) -> list[dict[str, Any]]:
    if not isinstance(chords, list):
        return []
    cleaned = []
    for chord in chords:
        if not isinstance(chord, dict):
            continue
        symbol = str(chord.get("symbol") or "").strip()
        if not symbol or len(symbol) > 32:
            continue
        cleaned.append({
            "symbol": symbol,
            "page": int(chord.get("page") or 0),
            "line": int(chord.get("line") or 0),
        })
    return cleaned


def clean_pages(pages: object) -> list[dict[str, Any]]:
    if not isinstance(pages, list):
        return []
    cleaned = []
    for index, page in enumerate(pages):
        if not isinstance(page, dict):
            continue
        lines = page.get("lines") or []
        if not isinstance(lines, list):
            continue
        cleaned.append({
            "page": int(page.get("page") if page.get("page") is not None else index),
            "lines": [str(line)[:500] for line in lines[:80]],
        })
    return cleaned


def clean_tags(tags: object) -> list[str]:
    if tags is None:
        return []
    if not isinstance(tags, list):
        raise ValueError("Tags must be a list.")
    cleaned = []
    for tag in tags:
        text = str(tag or "").strip()
        if not text:
            continue
        if len(text) > 32 or any(ord(ch) < 32 for ch in text):
            raise ValueError("Tags are short labels, up to 32 characters.")
        if text not in cleaned:
            cleaned.append(text)
        if len(cleaned) > 12:
            raise ValueError("A take can have up to 12 tags.")
    return cleaned


class TakeStore:
    def __init__(self, root: Path):
        self.root = Path(root)
        self._lock = threading.Lock()

    def ensure(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "takes").mkdir(parents=True, exist_ok=True)
        (self.root / "songs").mkdir(parents=True, exist_ok=True)

    def take_dir(self, song_id: str, session_id: str) -> Path:
        song_id = require_id(song_id, "songId")
        session_id = require_id(session_id, "sessionId")
        return self.root / "takes" / song_id / session_id

    def _notes_path(self) -> Path:
        return self.root / "take-notes.json"

    def _read_notes(self) -> dict[str, Any]:
        path = self._notes_path()
        if not path.is_file():
            return {}
        payload = json.loads(path.read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else {}

    def _write_notes(self, notes: dict[str, Any]) -> None:
        _atomic_text(self._notes_path(), json.dumps(notes, indent=2) + "\n")

    def _song_path(self, song_id: str) -> Path:
        return self.root / "songs" / f"{require_id(song_id, 'songId')}.json"

    def save_song(self, body: dict[str, Any]) -> dict[str, Any]:
        song_id = require_id(body.get("songId"), "songId")
        title = str(body.get("title") or "").strip()[:200]
        chart_key = str(body.get("chartKey") or body.get("key") or "C").strip()[:16] or "C"
        key = str(body.get("key") or chart_key).strip()[:16] or chart_key
        capo = body.get("capo")
        if capo is None or capo == "":
            capo_value: int | None = 0
        else:
            capo_value = int(capo)
            if capo_value < 0 or capo_value > 15:
                raise ValueError("Capo must be from 0 to 15.")
        sheet = str(body.get("chordSheet") or "")
        if len(sheet) > 100_000:
            raise ValueError("That chord sheet is too long.")
        if sheet.strip():
            built = build_chart(sheet, chart_key, key)
            chords = built["chords"]
            pages = built["pages"]
        else:
            chords = clean_chords(body.get("chords"))
            pages = clean_pages(body.get("pages"))
            shift = semitones_between(chart_key, key)
            if shift and chords:
                chords, _shifted = transpose_chart(chords, chart_key, shift)
                pages = clean_pages(transpose_pages(pages, shift))
        song = {
            "songId": song_id,
            "title": title,
            "chartKey": chart_key,
            "key": key,
            "capo": capo_value,
            "chordSheet": sheet,
            "chords": chords,
            "pages": pages,
        }
        with self._lock:
            self.ensure()
            _atomic_text(self._song_path(song_id), json.dumps(song, indent=2) + "\n")
        return self.present_song(song)

    def present_song(self, song: dict[str, Any]) -> dict[str, Any]:
        sheet = str(song.get("chordSheet") or "")
        chart_key = str(song.get("chartKey") or song.get("key") or "C")
        key = str(song.get("key") or chart_key)
        if sheet.strip():
            built = build_chart(sheet, chart_key, key)
            song = dict(song)
            song["chords"] = built["chords"]
            song["pages"] = built["pages"]
        return song

    def _manifest_pages(self, record: dict[str, Any]) -> dict[str, Any]:
        directory = Path(str(record.get("directory") or ""))
        path = directory / "manifest.json"
        if not path.is_file():
            return {}
        payload = json.loads(path.read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else {}

    def _train_config(self) -> dict[str, Any]:
        from turn.config import load_config

        path = self.root.parent / "config" / "default.yaml"
        return load_config(path if path.is_file() else None)

    def list_songs(self) -> list[dict[str, Any]]:
        self.ensure()
        cfg = self._train_config()
        by_id: dict[str, dict[str, Any]] = {}
        takes_root = self.root / "takes"
        if takes_root.is_dir():
            for record in discover_takes(takes_root):
                if skip_reasons(record, cfg):
                    continue
                song_id = str(record.get("song_id") or "")
                if not song_id:
                    continue
                header = self._manifest_pages(record)
                current = by_id.get(song_id)
                candidate = {
                    "songId": song_id,
                    "title": record.get("title") or header.get("title") or "",
                    "chartKey": record.get("chart_key") or record.get("key") or "C",
                    "key": record.get("key") or "C",
                    "capo": record.get("capo") if record.get("capo") is not None else 0,
                    "chordSheet": "",
                    "chords": list(record.get("chords") or []),
                    "pages": clean_pages(header.get("pages")),
                    "fromTakes": True,
                }
                if current is None or (candidate["pages"] and not current.get("pages")):
                    by_id[song_id] = candidate
        songs_dir = self.root / "songs"
        if songs_dir.is_dir():
            for path in sorted(songs_dir.glob("*.json")):
                payload = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(payload, dict) and payload.get("songId"):
                    presented = self.present_song(payload)
                    presented["fromTakes"] = False
                    by_id[str(presented["songId"])] = presented
        songs = list(by_id.values())
        songs.sort(key=lambda song: (str(song.get("title") or "").lower(), str(song.get("songId"))))
        return songs

    def get_song(self, song_id: str) -> dict[str, Any]:
        song_id = require_id(song_id, "songId")
        for song in self.list_songs():
            if song.get("songId") == song_id:
                return song
        raise FileNotFoundError(f"No song {song_id}.")

    def _resolve_chart(self, body: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str, str, int | None, str]:
        song_id = require_id(body.get("songId"), "songId")
        saved: dict[str, Any] | None = None
        path = self._song_path(song_id)
        if path.is_file():
            payload = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(payload, dict):
                saved = payload
        chart_key = str(body.get("chartKey") or (saved or {}).get("chartKey") or body.get("key") or "C").strip()[:16] or "C"
        key = str(body.get("key") or (saved or {}).get("key") or chart_key).strip()[:16] or chart_key
        title = str(body.get("title") or (saved or {}).get("title") or "").strip()[:200]
        if "capo" in body and body.get("capo") is not None and body.get("capo") != "":
            capo: int | None = int(body.get("capo"))
        elif saved is not None and saved.get("capo") is not None:
            capo = int(saved.get("capo"))
        else:
            capo = 0
        if capo is not None and (capo < 0 or capo > 15):
            raise ValueError("Capo must be from 0 to 15.")
        sheet = str(body.get("chordSheet") or (saved or {}).get("chordSheet") or "")
        if sheet.strip():
            built = build_chart(sheet, chart_key, key)
            return built["chords"], clean_pages(built["pages"]), chart_key, key, capo, title
        chords = clean_chords(body.get("chords"))
        pages = clean_pages(body.get("pages"))
        if not chords and saved is not None:
            origin = str(saved.get("key") or chart_key)
            chords = clean_chords(saved.get("chords"))
            pages = clean_pages(saved.get("pages"))
            shift = semitones_between(origin, key)
            if shift and chords:
                chords, _shifted = transpose_chart(chords, origin, shift)
                pages = clean_pages(transpose_pages(pages, shift))
        return chords, pages, chart_key, key, capo, title

    def write_audio(self, song_id: str, session_id: str, part: int, ext: str, payload: bytes) -> str:
        if not payload:
            raise ValueError("Audio was empty.")
        if len(payload) > 80_000_000:
            raise ValueError("Audio is larger than 80 MB.")
        part = part_number(part)
        ext = audio_ext(ext)
        directory = self.take_dir(song_id, session_id)
        name = part_names(part, ext)["audio"]
        with self._lock:
            directory.mkdir(parents=True, exist_ok=True)
            _atomic_bytes(directory / name, payload)
        return name

    def write_chunk(self, body: dict[str, Any]) -> dict[str, Any]:
        song_id = require_id(body.get("songId"), "songId")
        session_id = require_id(body.get("sessionId"), "sessionId")
        part = part_number(body.get("part") or 1)
        start = body.get("start", 0)
        end = body.get("end", start)
        if isinstance(start, bool) or isinstance(end, bool) or not isinstance(start, (int, float)) or not isinstance(end, (int, float)):
            raise ValueError("Chunk start and end must be milliseconds.")
        start_ms = int(round(float(start)))
        end_ms = int(round(float(end)))
        if end_ms < start_ms:
            raise ValueError("Chunk end is before its start.")
        events = clean_events(body.get("events"))
        finished = bool(body.get("finished"))
        source = str(body.get("source") or "mic")
        if source not in TAKE_SOURCES:
            raise ValueError("Source must be mic, import, or s3.")
        encoded = body.get("audioBase64")
        if encoded:
            try:
                audio = base64.b64decode(encoded, validate=True)
            except Exception as exc:
                raise ValueError("Audio was not valid base64.") from exc
            self.write_audio(song_id, session_id, part, str(body.get("audioExt") or "wav"), audio)
        audio_ext_name = str(body.get("audioExt") or "").strip().lower().lstrip(".")
        chords, pages, chart_key, key, capo, title = self._resolve_chart(body)
        directory = self.take_dir(song_id, session_id)
        with self._lock:
            directory.mkdir(parents=True, exist_ok=True)
            manifest_path = directory / "manifest.json"
            if manifest_path.is_file():
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                if not isinstance(manifest, dict):
                    manifest = {}
            else:
                manifest = {}
            recorded_at = manifest.get("recordedAt")
            if not isinstance(recorded_at, str):
                incoming = body.get("recordedAt")
                recorded_at = require_recorded_at(incoming) if incoming else _now_stamp()
            names = part_names(part, audio_ext_name or "webm")
            audio_name = None
            if audio_ext_name:
                candidate = part_names(part, audio_ext(audio_ext_name))["audio"]
                if (directory / candidate).is_file():
                    audio_name = candidate
            else:
                for ext in ("webm", "wav", "flac", "ogg", "mp3", "m4a"):
                    candidate = part_names(part, ext)["audio"]
                    if (directory / candidate).is_file():
                        audio_name = candidate
                        break
            part_doc = {
                "chunk": part,
                "start": start_ms,
                "end": end_ms,
                "frames": [],
                "events": events,
            }
            _atomic_text(directory / names["json"], json.dumps(part_doc, indent=2) + "\n")
            chunks = [chunk for chunk in (manifest.get("chunks") or []) if int(chunk.get("part") or 0) != part]
            listed: dict[str, Any] = {
                "part": part,
                "start": start_ms,
                "end": end_ms,
                "session": names["json"],
            }
            if audio_name:
                listed["audio"] = audio_name
            chunks.append(listed)
            chunks.sort(key=lambda chunk: int(chunk.get("part") or 0))
            header = {
                "version": 1,
                "songId": song_id,
                "sessionId": session_id,
                "title": title,
                "chartKey": chart_key,
                "key": key,
                "capo": capo,
                "userAgent": str(body.get("userAgent") or "oslyn-dashboard")[:300],
                "appVersion": "0.1.0",
                "commit": "dashboard",
                "recordedAt": recorded_at,
                "chords": chords,
                "pages": pages,
                "chunks": chunks,
                "finished": finished,
                "mode": "train",
            }
            _atomic_text(manifest_path, json.dumps(header, indent=2) + "\n")
            self._remember_source(song_id, session_id, source)
            if finished:
                self._publish_locked()
        return {
            "id": f"{song_id}/{session_id}",
            "songId": song_id,
            "sessionId": session_id,
            "part": part,
            "finished": finished,
            "audio": audio_name,
            "events": len(events),
        }

    def _remember_source(self, song_id: str, session_id: str, source: str) -> None:
        notes = self._read_notes()
        key = f"{song_id}/{session_id}"
        entry = notes.get(key)
        if not isinstance(entry, dict):
            entry = {"tags": [], "excluded": False}
        if source and not entry.get("source"):
            entry["source"] = source
        entry.setdefault("tags", [])
        entry.setdefault("excluded", False)
        notes[key] = entry
        self._write_notes(notes)

    def set_notes(self, song_id: str, session_id: str, tags: object, excluded: bool) -> dict[str, Any]:
        song_id = require_id(song_id, "songId")
        session_id = require_id(session_id, "sessionId")
        directory = self.take_dir(song_id, session_id)
        if not (directory / "manifest.json").is_file():
            raise FileNotFoundError(f"No take {song_id}/{session_id}.")
        cleaned = clean_tags(tags)
        with self._lock:
            notes = self._read_notes()
            key = f"{song_id}/{session_id}"
            entry = notes.get(key) if isinstance(notes.get(key), dict) else {}
            entry = dict(entry)
            entry["tags"] = cleaned
            entry["excluded"] = bool(excluded)
            notes[key] = entry
            self._write_notes(notes)
            self._publish_locked()
        return {"id": key, "tags": cleaned, "excluded": bool(excluded), "source": entry.get("source") or ""}

    def _publish_locked(self) -> int:
        takes_root = self.root / "takes"
        if not takes_root.is_dir():
            return 0
        records = import_local(takes_root, self.root, "all", None)
        eligible = [record for record in records if not skip_reasons(record, self._train_config())]
        excluded = {key for key, note in self._read_notes().items() if isinstance(note, dict) and note.get("excluded")}
        kept = [record for record in eligible if str(record.get("id")) not in excluded]
        lines = [json.dumps(record, ensure_ascii=False) for record in kept]
        _atomic_text(self.root / "dataset.jsonl", "\n".join(lines) + ("\n" if lines else ""))
        return len(kept)

    def remove_local_take(self, song_id: str, session_id: str) -> list[str]:
        """Delete local folders for this session. Does not touch S3."""
        song_id = require_id(song_id, "songId")
        session_id = require_id(session_id, "sessionId")
        song_root = self.root / "takes" / song_id
        removed: list[str] = []
        if song_root.is_dir():
            for child in list(song_root.iterdir()):
                if not child.is_dir():
                    continue
                loaded = load_take_directory(child)
                if not loaded:
                    continue
                if str(loaded.get("song_id") or "") != song_id or str(loaded.get("session_id") or "") != session_id:
                    continue
                shutil.rmtree(child)
                removed.append(str(child))
        with self._lock:
            self._publish_locked()
        return removed

    def publish(self) -> int:
        with self._lock:
            self.ensure()
            return self._publish_locked()

    def list_takes(self, song_id: str | None = None) -> tuple[list[dict[str, Any]], int]:
        """Visible takes, and how many were hidden for being short or tapless."""
        if song_id:
            song_id = require_id(song_id, "songId")
        takes_root = self.root / "takes"
        if not takes_root.is_dir():
            return [], 0
        cfg = self._train_config()
        notes = self._read_notes()
        rows = []
        hidden = 0
        for record in discover_takes(takes_root):
            if song_id and record.get("song_id") != song_id:
                continue
            if skip_reasons(record, cfg):
                hidden += 1
                continue
            note = notes.get(record["id"])
            if not isinstance(note, dict):
                note = {}
            taps = expected_times_ms(record.get("events") or [])
            rows.append({
                "id": record["id"],
                "songId": record.get("song_id"),
                "sessionId": record.get("session_id"),
                "title": record.get("title") or "",
                "key": record.get("key") or "",
                "chartKey": record.get("chart_key") or "",
                "capo": record.get("capo"),
                "mode": record.get("mode") or "",
                "durationMs": int(record.get("duration_ms") or 0),
                "taps": len(taps),
                "tapTimesMs": taps,
                "source": note.get("source") or record.get("mode") or "",
                "tags": list(note.get("tags") or []),
                "excluded": bool(note.get("excluded")),
                "finished": bool(record.get("finished")),
                "audio": [Path(str(item.get("path"))).name for item in record.get("audio") or []],
                "events": len(record.get("events") or []),
            })
        return rows, hidden

    def find_take_dir(self, song_id: str, session_id: str) -> Path:
        """The richest folder for this song and session, whatever it is named."""
        song_id = require_id(song_id, "songId")
        session_id = require_id(session_id, "sessionId")
        candidates: list[Path] = []
        song_root = self.root / "takes" / song_id
        canonical = song_root / session_id
        if (canonical / "manifest.json").is_file() or (canonical / "session.json").is_file():
            candidates.append(canonical)
        if song_root.is_dir():
            for child in song_root.iterdir():
                if not child.is_dir() or child in candidates:
                    continue
                loaded = load_take_directory(child)
                if (
                    loaded
                    and str(loaded.get("song_id") or "") == song_id
                    and str(loaded.get("session_id") or "") == session_id
                ):
                    candidates.append(child)
        if not candidates:
            raise FileNotFoundError(f"No take {song_id}/{session_id}.")

        def score(path: Path) -> tuple[int, int, int, int]:
            loaded = load_take_directory(path)
            return take_richness(loaded) if loaded else (0, 0, 0, 0)

        return max(candidates, key=score)

    def load_record(self, song_id: str, session_id: str) -> dict[str, Any]:
        directory = self.find_take_dir(song_id, session_id)
        record = load_take_directory(directory)
        if record is None:
            raise FileNotFoundError(f"No take {song_id}/{session_id}.")
        return record

    def detail(self, song_id: str, session_id: str) -> dict[str, Any]:
        record = self.load_record(song_id, session_id)
        header = self._manifest_pages(record)
        notes = self._read_notes()
        note = notes.get(record["id"])
        if not isinstance(note, dict):
            note = {}
        taps = expected_times_ms(record.get("events") or [])
        return {
            "id": record["id"],
            "songId": record.get("song_id"),
            "sessionId": record.get("session_id"),
            "title": record.get("title") or "",
            "key": record.get("key") or "",
            "chartKey": record.get("chart_key") or "",
            "capo": record.get("capo"),
            "mode": record.get("mode") or "",
            "durationMs": int(record.get("duration_ms") or 0),
            "finished": bool(record.get("finished")),
            "chords": record.get("chords") or [],
            "pages": clean_pages(header.get("pages")),
            "events": record.get("events") or [],
            "chunks": header.get("chunks") or [],
            "taps": len(taps),
            "tapTimesMs": taps,
            "source": note.get("source") or record.get("mode") or "",
            "tags": list(note.get("tags") or []),
            "excluded": bool(note.get("excluded")),
            "audio": [
                {"name": Path(str(item.get("path"))).name, "startMs": item.get("start_ms", 0)}
                for item in record.get("audio") or []
            ],
            "recordedAt": header.get("recordedAt") or "",
        }

    def audio_file(self, song_id: str, session_id: str, name: str) -> Path:
        if "/" in name or "\\" in name or name.startswith("."):
            raise ValueError("That is not a part file.")
        if not name.startswith("part-"):
            raise ValueError("That is not a part file.")
        directory = self.find_take_dir(song_id, session_id)
        path = directory / name
        if not path.is_file():
            raise FileNotFoundError(f"No audio {name}.")
        return path
