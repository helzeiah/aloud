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


def split_sentences(text: str) -> list[str]:
    """Split on sentence boundaries only. Newlines are hard boundaries
    (paragraphs, bullet lists, headings)."""
    out: list[str] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        parts, last = [], 0
        for m in _BOUNDARY.finditer(line):
            parts.append(line[last:m.start()])
            last = m.end()
        parts.append(line[last:])

        for part in parts:
            part = part.strip()
            if not part:
                continue
            if out and _ends_with_abbrev(out[-1]):
                out[-1] = f"{out[-1]} {part}"
            else:
                out.append(part)
    return out
