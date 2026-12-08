"""Chord sheet to the pages the desk shows, and the chords a take stores.

Page and line indexes match ``turn.chart.parse_chord_sheet``. The manifest
stores chords already transposed into the sounding key, which is what Train me
writes. Capo is not applied.
"""

from __future__ import annotations

import re
from typing import Any

from turn.chart import _line_kind, chord_tokens_on_line, is_chord_token, slide_chunk_sizes
from turn.chords import semitones_between, transpose_chart, transpose_symbol


def _transpose_line(line: str, semitones: int) -> str:
    if not semitones:
        return line

    def swap(match: re.Match[str]) -> str:
        token = match.group(0)
        if is_chord_token(token):
            return transpose_symbol(token, semitones)
        return token

    return re.sub(r"\S+", swap, line)


def page_sheet(text: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Display pages plus ``{symbol, page, line}`` in the written key."""
    sections: list[list[dict[str, Any]]] = [[]]
    section_name = ""
    section_names: list[str] = [""]
    for raw in (text or "").replace("\r\n", "\n").split("\n"):
        kind = _line_kind(raw)
        if kind == "annotation":
            section_name = raw.strip()
            if sections[-1]:
                sections.append([])
                section_names.append(section_name)
            else:
                section_names[-1] = section_name
            continue
        if kind != "chord":
            if kind == "lyric" and raw.strip() and sections[-1]:
                sections[-1][-1]["lyrics"].append(raw.rstrip())
            continue
        symbols = chord_tokens_on_line(raw)
        if not symbols:
            continue
        sections[-1].append({"line": raw.rstrip(), "symbols": symbols, "lyrics": []})
    if sections and not sections[-1]:
        sections.pop()
        section_names.pop()

    pages: list[dict[str, Any]] = []
    chords: list[dict[str, Any]] = []
    page_no = 0
    for section, name in zip(sections, section_names):
        phrases = list(section)
        for size in slide_chunk_sizes(len(phrases)):
            chunk, phrases = phrases[:size], phrases[size:]
            lines: list[str] = []
            for line_index, phrase in enumerate(chunk):
                lines.append(phrase["line"])
                lines.extend(phrase["lyrics"])
                for symbol in phrase["symbols"]:
                    chords.append({"symbol": symbol, "page": page_no, "line": line_index})
            pages.append({"page": page_no, "lines": lines, "section": name})
            page_no += 1
    return pages, chords


def transpose_pages(pages: list[dict[str, Any]], semitones: int) -> list[dict[str, Any]]:
    if not semitones:
        return [dict(page) for page in pages]
    shifted = []
    for page in pages:
        copy = dict(page)
        copy["lines"] = [_transpose_line(str(line), semitones) for line in page.get("lines") or []]
        shifted.append(copy)
    return shifted


def build_chart(sheet: str, chart_key: str, sounding_key: str) -> dict[str, Any]:
    """Pages and chords in the sounding key. Degrees match the written chart."""
    pages, chords = page_sheet(sheet)
    origin = (chart_key or sounding_key or "C").strip() or "C"
    target = (sounding_key or origin).strip() or origin
    shift = semitones_between(origin, target)
    if shift:
        chords, _key = transpose_chart(chords, origin, shift)
        pages = transpose_pages(pages, shift)
    return {"pages": pages, "chords": chords, "chartKey": origin, "key": target, "shift": shift}
