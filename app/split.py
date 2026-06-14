"""
Sentence splitting without spaCy.

spaCy/thinc was the source of the app's segfaults (blis kernels crash under
concurrent use — see DiagnosticReports Python-2026-06-08-*.ips), and a full
NLP pipeline is overkill for finding sentence boundaries. A small regex
splitter is instant, allocation-free, and has no native code.
"""

import re

# Common abbreviations that end with '.' but don't end a sentence.
_ABBREVS = {
    "mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "vs", "etc", "inc",
    "ltd", "co", "corp", "dept", "est", "fig", "gen", "gov", "hon", "no",
    "rev", "approx", "appt", "apt", "ave", "blvd", "capt", "col", "sgt",
    "lt", "cmdr", "min", "max", "misc", "ph", "univ", "vol", "e.g", "i.e",
    "u.s", "u.k", "a.m", "p.m",
}

# Boundary after .!?… optionally followed by closing quotes/brackets (which
# stay attached to the left sentence — fixed-width lookbehinds, so one each).
_BOUNDARY = re.compile(
    r"(?:(?<=[.!?…])|(?<=[.!?…][\)\"'”’])|(?<=[.!?…][\)\"'”’][\)\"'”’]))\s+"
)


def _ends_with_abbrev(chunk: str) -> bool:
    last = chunk.rstrip(".!?…)\"'”’").rsplit(None, 1)
    if not last:
        return False
    word = last[-1].lower().rstrip(".")
    # Single letters ("J. Smith"), dotted acronyms ("D.C.") and known
    # abbreviations don't end sentences.
    return len(word) == 1 or "." in word or word in _ABBREVS


_LINE = re.compile(r"[^\n\r]+")


def split_spans(text: str) -> list[tuple[int, int]]:
    """Sentence spans as (start, end) indices into *text*, so callers can map
    each sentence (and its words) back to positions in the source document
    for in-place highlighting. Overlong sentences are kokoro-mlx's problem:
    it chunks internally at its 510-phoneme context limit."""
    spans: list[tuple[int, int]] = []
    # Newlines are hard boundaries (paragraphs, bullet lists, headings).
    for line_match in _LINE.finditer(text):
        line, base = line_match.group(), line_match.start()
        parts: list[tuple[int, int]] = []
        last = 0
        for m in _BOUNDARY.finditer(line):
            parts.append((last, m.start()))
            last = m.end()
        parts.append((last, len(line)))

        merged: list[tuple[int, int]] = []
        for s, e in parts:
            if not line[s:e].strip():
                continue
            if merged and _ends_with_abbrev(line[merged[-1][0]:merged[-1][1]]):
                merged[-1] = (merged[-1][0], e)
            else:
                merged.append((s, e))

        for s, e in merged:
            seg = line[s:e]
            s += len(seg) - len(seg.lstrip())
            e -= len(seg) - len(seg.rstrip())
            if s < e:
                spans.append((base + s, base + e))
    return spans


def split_sentences(text: str) -> list[str]:
    return [text[s:e] for s, e in split_spans(text)]
