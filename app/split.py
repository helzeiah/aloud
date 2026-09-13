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


# A line with something on it: whitespace-only lines are skipped, so a
# "blank" line padded with spaces still counts as a paragraph break.
_LINE = re.compile(r"[^\n\r]*\S[^\n\r]*")


def _newlines(gap: str) -> int:
    """Line breaks in *gap*. CRLF counts once, not twice, or every wrapped
    Windows line would look like a blank line."""
    return gap.replace("\r\n", "\n").count("\n") + gap.replace("\r\n", "").count("\r")


# List markers: "- ", "* ", "1. ", "(2) ", "(a) ", … Lettered items must keep
# their parenthesis: a bare "b. " is far more often a word than a list.
_BULLET = re.compile(r"(?:[-*+\u2022\u00b7\u2023\u25aa\u25e6\u2013\u2014>]|\(?\d{1,3}[.)]|\(?[a-zA-Z]\))\s")


def is_hard_break(text: str, start: int, end: int) -> bool:
    r"""Does the whitespace text[start:end] separate two paragraphs, rather
    than being a soft wrap inside one?

    Text copied out of PDFs, e-readers and fixed-width panes is hard-wrapped
    mid-sentence, so treating every newline as a boundary chopped sentences
    into fragments ("...deemed the" / "most knowledgeable.") and read them
    with a full stop's worth of prosody at each wrap. Only a blank line or a
    list marker means a genuinely new block; a bare newline is just a wrap,
    and any real sentence end inside it is found by _BOUNDARY anyway (\s+
    matches newlines).
    """
    breaks = _newlines(text[start:end])
    if not breaks:
        return False
    if breaks > 1:          # blank line = new paragraph
        return True
    return bool(_BULLET.match(text, end))


def _blocks(text: str) -> list[tuple[int, int]]:
    """Spans between hard breaks; soft-wrapped lines stay in one block."""
    blocks: list[tuple[int, int]] = []
    for m in _LINE.finditer(text):
        if blocks and not is_hard_break(text, blocks[-1][1], m.start()):
            blocks[-1] = (blocks[-1][0], m.end())
        else:
            blocks.append((m.start(), m.end()))
    return blocks


def split_spans(text: str) -> list[tuple[int, int]]:
    """Sentence spans as (start, end) indices into *text*, so callers can map
    each sentence (and its words) back to positions in the source document
    for in-place highlighting. Overlong sentences are kokoro-mlx's problem:
    it chunks internally at its 510-phoneme context limit.

    A span may contain newlines (a sentence wrapped across lines); callers
    re-join it word by word, so the wrap disappears from the spoken text."""
    spans: list[tuple[int, int]] = []
    for block_start, block_end in _blocks(text):
        block, base = text[block_start:block_end], block_start
        parts: list[tuple[int, int]] = []
        last = 0
        for m in _BOUNDARY.finditer(block):
            parts.append((last, m.start()))
            last = m.end()
        parts.append((last, len(block)))

        merged: list[tuple[int, int]] = []
        for s, e in parts:
            if not block[s:e].strip():
                continue
            if merged and _ends_with_abbrev(block[merged[-1][0]:merged[-1][1]]):
                merged[-1] = (merged[-1][0], e)
            else:
                merged.append((s, e))

        for s, e in merged:
            seg = block[s:e]
            s += len(seg) - len(seg.lstrip())
            e -= len(seg) - len(seg.rstrip())
            if s < e:
                spans.append((base + s, base + e))
    return spans


def split_sentences(text: str) -> list[str]:
    return [text[s:e] for s, e in split_spans(text)]
