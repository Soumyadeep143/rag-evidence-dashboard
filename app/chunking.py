"""Split markdown documentation into retrievable chunks with real provenance.

Every chunk keeps the file it came from, the heading path inside that file and
its character offsets in the source, so a reader can open the original document
and check the passage without trusting the model.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, asdict

TARGET_CHARS = 900
MAX_CHARS = 1400
MIN_CHARS = 160
OVERLAP = 120

HEADING = re.compile(r"^(#{1,4})\s+(.*)$", re.MULTILINE)
# Material for MkDocs writes explicit anchors as "Heading { #anchor }"; keep the
# words a reader sees and drop the anchor syntax.
ANCHOR = re.compile(r"\s*\{[^}]*#[-\w]+[^}]*\}\s*$")


def clean_heading(text: str) -> str:
    return ANCHOR.sub("", text).strip()


@dataclass
class Chunk:
    ord: int
    heading_path: str
    text: str
    char_start: int
    char_end: int

    def as_dict(self) -> dict:
        return asdict(self)


def _sections(markdown: str) -> list[tuple[str, int, int]]:
    """Return (heading_path, start, end) for each leaf section of the document."""
    marks = [(m.start(), len(m.group(1)), clean_heading(m.group(2))) for m in HEADING.finditer(markdown)]
    if not marks:
        return [("", 0, len(markdown))]
    sections: list[tuple[str, int, int]] = []
    stack: list[tuple[int, str]] = []
    for index, (start, level, title) in enumerate(marks):
        end = marks[index + 1][0] if index + 1 < len(marks) else len(markdown)
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, title))
        path = " > ".join(t for _, t in stack)
        sections.append((path, start, end))
    return sections


def _windows(text: str, offset: int) -> list[tuple[str, int, int]]:
    """Split a section body into overlapping windows on paragraph boundaries."""
    if len(text) <= MAX_CHARS:
        return [(text, offset, offset + len(text))] if text.strip() else []
    pieces: list[tuple[str, int, int]] = []
    start = 0
    while start < len(text):
        hard_end = min(start + TARGET_CHARS, len(text))
        end = hard_end
        if hard_end < len(text):
            window = text[start:hard_end]
            cut = max(window.rfind("\n\n"), window.rfind("\n"))
            if cut > TARGET_CHARS // 2:
                end = start + cut
        body = text[start:end]
        if body.strip():
            pieces.append((body, offset + start, offset + end))
        if end >= len(text):
            break
        start = max(end - OVERLAP, start + 1)
    return pieces


def chunk_markdown(markdown: str) -> list[Chunk]:
    chunks: list[Chunk] = []
    for path, start, end in _sections(markdown):
        body = markdown[start:end]
        if not body.strip():
            continue
        for text, window_start, window_end in _windows(body, start):
            cleaned = text.strip()
            if len(cleaned) < MIN_CHARS and chunks:
                # Fold a stub section into the previous chunk instead of shipping noise.
                previous = chunks[-1]
                previous.text = f"{previous.text}\n\n{cleaned}".strip()
                previous.char_end = window_end
                continue
            chunks.append(
                Chunk(
                    ord=len(chunks),
                    heading_path=path,
                    text=cleaned,
                    char_start=window_start,
                    char_end=window_end,
                )
            )
    return chunks


def document_title(markdown: str, fallback: str) -> str:
    match = re.search(r"^#\s+(.*)$", markdown, re.MULTILINE)
    if match:
        return clean_heading(match.group(1))
    return fallback
