"""Key-relative chord degrees.

The chromatic walk matches ``distanceFromKey`` in ``web/core/oslyn.ts``.
A chord's root is counted in semitone steps from the sounding jam key
(the manifest ``key``), not from the written chart key and not from the capo.
The same progression in two keys becomes the same token sequence.
"""

from __future__ import annotations

import re
from typing import Any

import numpy as np

# Preferred spelling first, then enharmonics. Index 0 is A, matching oslyn.ts.
KEY_DISTANCE_MAP: list[list[str]] = [
    ["A", "G##", "Bbb"],
    ["Bb", "A#", "Cbb"],
    ["B", "Cb", "A##"],
    ["C", "B#"],
    ["C#", "Db", "B##"],
    ["D", "C##", "Ebb"],
    ["Eb", "D#", "Fbb"],
    ["E", "Fb", "D##"],
    ["F", "E#", "Gbb"],
    ["F#", "Gb", "E##"],
    ["G", "F##", "Abb"],
    ["Ab", "G#"],
]

KEY_RE = re.compile(r"^[A-Ga-g](?:##?|bb?)?$")
SYMBOL_RE = re.compile(r"^([A-G](?:#|b|♯|♭)?)(.*)$", re.IGNORECASE)

PAD = 0
LINE = 1
PAGE = 2
ROOT0 = 3
N_ROOT = 12
QUALITIES = [
    "maj", "min", "7", "maj7", "m7", "sus2", "sus4", "sus",
    "dim", "aug", "add", "6", "9", "5", "other",
]
QUAL0 = ROOT0 + N_ROOT
BASS0 = QUAL0 + len(QUALITIES)
VOCAB_SIZE = BASS0 + N_ROOT


def key_index(name: str) -> int:
    for index, row in enumerate(KEY_DISTANCE_MAP):
        if name in row:
            return index
    return -1


def key_tonic(key: str) -> tuple[str, bool] | None:
    trimmed = (key or "").strip().replace("♯", "#").replace("♭", "b")
    minor = trimmed.endswith("m") and not trimmed.lower().endswith("maj")
    base = trimmed[:-1] if minor else trimmed
    if not base or not KEY_RE.fullmatch(base):
        return None
    name = base[0].upper() + base[1:]
    if key_index(name) < 0:
        return None
    return name, minor


def strip_chord_to_key(chord: str) -> str | None:
    """Root spelling, the same cuts as ``stripChordToKey`` in oslyn.ts."""
    head = re.split(r"(add|sus|maj|min|aug|dim|/)", chord, maxsplit=1)[0]
    head = re.split(r"(M|m)", head, maxsplit=1)[0]
    head = re.sub(r"[0-9]", "", head)
    if not KEY_RE.fullmatch(head):
        return None
    return head[0].upper() + head[1:]


def distance_from_key(note: str, key: str) -> int | None:
    tonic = key_tonic(key)
    root = strip_chord_to_key(note)
    if tonic is None or root is None:
        return None
    start = key_index(tonic[0])
    index = start
    for step in range(12):
        if root in KEY_DISTANCE_MAP[index]:
            return step
        index = 0 if index + 1 >= len(KEY_DISTANCE_MAP) else index + 1
    return None


def degree_of(symbol: str, key: str) -> int | None:
    parsed = parse_symbol(symbol)
    if parsed is None:
        return None
    return distance_from_key(parsed[0], key)


def parse_symbol(symbol: str) -> tuple[str, str, str] | None:
    match = SYMBOL_RE.match((symbol or "").strip())
    if not match:
        return None
    rest = match.group(2)
    slash = rest.find("/")
    if slash < 0:
        return match.group(1), rest, ""
    return match.group(1), rest[:slash], rest[slash + 1 :]


def quality_name(body: str) -> str:
    text = (body or "").strip().lower()
    if text.startswith("maj7") or text.startswith("major7"):
        return "maj7"
    if text.startswith("m7") or text.startswith("min7"):
        return "m7"
    if text.startswith("sus2"):
        return "sus2"
    if text.startswith("sus4"):
        return "sus4"
    if text.startswith("sus"):
        return "sus"
    if text.startswith("dim") or text.startswith("°"):
        return "dim"
    if text.startswith("aug") or text.startswith("+"):
        return "aug"
    if text.startswith("add"):
        return "add"
    if text.startswith("maj"):
        return "maj"
    if text.startswith("min") or text.startswith("m"):
        return "min"
    if text.startswith("7"):
        return "7"
    if text.startswith("6"):
        return "6"
    if text.startswith("9") or text.startswith("2"):
        return "9"
    if text.startswith("5"):
        return "5"
    if text == "":
        return "maj"
    return "other"


def quality_id(body: str) -> int:
    name = quality_name(body)
    return QUALITIES.index(name)


def transpose_note(name: str, semitones: int) -> str:
    spelling = strip_chord_to_key(name) or name
    index = key_index(spelling)
    if index < 0:
        return name
    return KEY_DISTANCE_MAP[(index + semitones) % 12][0]


def transpose_symbol(symbol: str, semitones: int) -> str:
    if not semitones:
        return symbol
    parsed = parse_symbol(symbol)
    if parsed is None:
        return symbol
    root, body, bass = parsed
    shifted = transpose_note(root, semitones) + body
    if bass:
        shifted += "/" + transpose_note(bass, semitones)
    return shifted


def transpose_key(key: str, semitones: int) -> str:
    tonic = key_tonic(key)
    if tonic is None:
        return key
    name, minor = tonic
    spelled = KEY_DISTANCE_MAP[(key_index(name) + semitones) % 12][0]
    return spelled + ("m" if minor else "")


def semitones_between(from_key: str, to_key: str) -> int:
    """Shortest signed distance, in -6..6. Same rule as ``semitonesBetween``."""
    origin = key_tonic(from_key)
    target = key_tonic(to_key)
    if origin is None or target is None:
        return 0
    delta = (key_index(target[0]) - key_index(origin[0])) % 12
    if delta > 6:
        delta -= 12
    return delta


def transpose_chart(chords: list[dict[str, Any]], key: str, semitones: int) -> tuple[list[dict[str, Any]], str]:
    """Move every symbol and the reference key by the same number of semitones."""
    if not semitones:
        return [dict(chord) for chord in chords], key
    shifted = []
    for chord in chords:
        copy = dict(chord)
        copy["symbol"] = transpose_symbol(str(chord.get("symbol", "")), semitones)
        shifted.append(copy)
    return shifted, transpose_key(key, semitones)


def chord_tokens(symbol: str, key: str) -> list[int]:
    parsed = parse_symbol(symbol)
    if parsed is None:
        return []
    root, body, bass = parsed
    degree = distance_from_key(root, key)
    if degree is None:
        return []
    tokens = [ROOT0 + degree, QUAL0 + quality_id(body)]
    if bass:
        bass_degree = distance_from_key(bass, key)
        if bass_degree is not None:
            tokens.append(BASS0 + bass_degree)
    return tokens


def tokens_for_page(chords: list[dict[str, Any]], key: str, page: int) -> list[int]:
    rows: dict[int, list[dict[str, Any]]] = {}
    for chord in chords:
        if int(chord.get("page", -1)) != int(page):
            continue
        rows.setdefault(int(chord.get("line", 0)), []).append(chord)
    tokens: list[int] = []
    for line in sorted(rows):
        for chord in rows[line]:
            tokens.extend(chord_tokens(str(chord.get("symbol", "")), key))
        tokens.append(LINE)
    return tokens


def encode_page_context(
    chords: list[dict[str, Any]],
    key: str,
    page: int,
    max_len: int,
) -> tuple[np.ndarray, np.ndarray]:
    """Current page, a page-break token, then the next page. Padded to ``max_len``."""
    current = tokens_for_page(chords, key, page)
    nxt = tokens_for_page(chords, key, page + 1)
    if len(current) + 1 + len(nxt) > max_len:
        next_budget = min(len(nxt), max(0, max_len // 3))
        current = current[: max(0, max_len - 1 - next_budget)]
        nxt = nxt[:next_budget]
    ids = (current + [PAGE] + nxt)[:max_len]
    mask = [1.0] * len(ids) + [0.0] * (max_len - len(ids))
    ids = ids + [PAD] * (max_len - len(ids))
    return np.asarray(ids, dtype=np.int64), np.asarray(mask, dtype=np.float32)


def degree_sequence(chords: list[dict[str, Any]], key: str) -> list[int | None]:
    return [degree_of(str(chord.get("symbol", "")), key) for chord in chords]


def vocab_document(cfg: dict[str, Any]) -> dict[str, Any]:
    return {
        "pad": PAD,
        "line": LINE,
        "page": PAGE,
        "root_offset": ROOT0,
        "qualities": list(QUALITIES),
        "quality_offset": QUAL0,
        "bass_offset": BASS0,
        "vocab_size": VOCAB_SIZE,
        "sample_rate": int(cfg["sample_rate"]),
        "hop_ms": int(cfg["hop_ms"]),
        "n_fft": int(cfg["n_fft"]),
        "n_mels": int(cfg["n_mels"]),
        "fmin": float(cfg["fmin"]),
        "fmax": float(cfg["fmax"]),
        "hidden": int(cfg["hidden"]),
        "chart_dim": int(cfg["chart_dim"]),
        "chart_len": int(cfg["chart_len"]),
        "mel": "htk",
        "log": "ln(mel_power + 1e-6)",
        "threshold": float(cfg["threshold"]),
        "cooldown_ms": int(cfg["cooldown_ms"]),
    }
