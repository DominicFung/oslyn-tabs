"""Chord-sheet text to page-ordered chord symbols.

Recorded takes already store this layout on the manifest. This parser is the
fallback when a take has no chords and the chart comes from a local JSON file
or from the AppSync ``getSong`` query. Page sizes follow ``slideChunkSizes``
in ``web/core/oslyn.ts`` (chunks of 2 or 3 lines, larger chunks first).
"""

from __future__ import annotations

import math
import re
from typing import Any

CHORD_TOKEN = re.compile(
    r"^[A-G](?:#|b|♯|♭)?"
    r"(?:maj7|maj|min7|min|m7|sus2|sus4|sus|dim|aug|add|m|M|\+|°|ø)?"
    r"(?:6/9|\d+)?"
    r"(?:(?:add|sus|maj|min|#|b|♯|♭)?\d+)*"
    r"(?:/[A-G](?:#|b|♯|♭)?)?$",
    re.IGNORECASE,
)
FRET_TOKEN = re.compile(r"^(?:[xX\d]{4,6})(?:\(\d+\))?$")
NO_CHORD = re.compile(r"^(?:\(N\.?C\.?\)|N\.?C\.?)$", re.IGNORECASE)


def slide_chunk_sizes(count: int, minimum: int = 2, maximum: int = 3) -> list[int]:
    if count <= 0:
        return []
    lo = max(1, int(minimum))
    hi = max(lo, int(maximum))
    if count <= hi:
        return [count]
    chunks = math.ceil(count / hi)
    while chunks > 1 and chunks * lo > count:
        chunks -= 1
    base = count // chunks
    extra = count - base * chunks
    sizes: list[int] = []
    for _ in range(chunks):
        size = base + (1 if extra > 0 else 0)
        extra -= 1 if extra > 0 else 0
        sizes.append(size)
    return sizes


def is_chord_token(token: str) -> bool:
    cleaned = re.sub(r"[^A-Za-z0-9#/()ø°+♯♭]", "", token)
    return bool(cleaned) and CHORD_TOKEN.fullmatch(cleaned) is not None


def _line_kind(line: str) -> str:
    text = line.strip()
    if not text:
        return "blank"
    if text.startswith("[") and "]" in text:
        return "annotation"
    tokens = text.replace("|", " ").split()
    if tokens and all(FRET_TOKEN.fullmatch(token) for token in tokens):
        return "blank"
    chords = 0
    others = 0
    for token in tokens:
        if NO_CHORD.fullmatch(token):
            continue
        if is_chord_token(token):
            chords += 1
        else:
            others += 1
    if chords and chords >= others:
        return "chord"
    return "lyric"


def chord_tokens_on_line(line: str) -> list[str]:
    found: list[str] = []
    for token in line.replace("|", " ").split():
        if NO_CHORD.fullmatch(token):
            continue
        cleaned = re.sub(r"[^A-Za-z0-9#/()ø°+♯♭]", "", token)
        if cleaned and CHORD_TOKEN.fullmatch(cleaned):
            found.append(cleaned)
    return found


def parse_chord_sheet(text: str) -> list[dict[str, Any]]:
    """Return ``{symbol, page, line}`` in sounding order, before any transpose."""
    phrases: list[list[str]] = []
    sections: list[list[list[str]]] = [[]]
    for raw in (text or "").replace("\r\n", "\n").split("\n"):
        kind = _line_kind(raw)
        if kind == "annotation":
            if sections[-1]:
                sections.append([])
            continue
        if kind != "chord":
            continue
        symbols = chord_tokens_on_line(raw)
        if symbols:
            sections[-1].append(symbols)
    if not sections[-1]:
        sections.pop()
    page = 0
    chords: list[dict[str, Any]] = []
    for section in sections:
        phrases = list(section)
        for size in slide_chunk_sizes(len(phrases)):
            chunk, phrases = phrases[:size], phrases[size:]
            for line_index, symbols in enumerate(chunk):
                for symbol in symbols:
                    chords.append({"symbol": symbol, "page": page, "line": line_index})
            page += 1
    return chords
