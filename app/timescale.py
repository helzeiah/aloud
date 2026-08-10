"""
WSOLA time-stretch — speed control for engines that have none.

Kokoro takes a `speed` argument and re-times the phoneme durations natively,
which always sounds better than post-processing. Qwen3-TTS has no such knob
(mlx-audio's `speed=` is accepted but documented as "not directly supported
yet"), so the Speed menu would silently do nothing for it.

Naive resampling would fix the duration but shift the pitch — the chipmunk
effect. WSOLA (waveform-similarity overlap-add) instead reads the input at a
different hop than it writes the output, and slides each grain by up to
±`_SEARCH` samples to the offset that best correlates with what the previous
grain would naturally have continued into. Pitch is untouched because the
grains themselves are never resampled; only how often they repeat/skip
changes. This is what audiobook players do, and at the 0.8–1.5× range the
menu offers it is close to transparent on speech.

`Stretcher` is the same algorithm fed incrementally, for streamed
synthesis: grain phase and the overlap tail carry across chunk boundaries,
so the output is continuous. Stretching each ~2 s chunk independently would
restart the grain phase at every boundary and click.
"""

import numpy as np

_FRAME = 1024        # ~43 ms at 24 kHz — a few pitch periods of adult speech
_SEARCH = 192        # ±8 ms of slack for the similarity search


def stretch(audio: np.ndarray, rate: float) -> np.ndarray:
    """Return `audio` played `rate`× faster, at the original pitch.

    rate > 1 shortens, rate < 1 lengthens. Returns the input untouched when
    the change would be inaudible or the clip is too short to overlap-add.
    """
    x = np.ascontiguousarray(audio, dtype=np.float32).reshape(-1)
    if abs(rate - 1.0) < 0.01 or len(x) < 2 * _FRAME + _SEARCH:
        return x

    hop_out = _FRAME // 2                    # 50% overlap → Hann sums to ~1
    hop_in = max(1, int(round(hop_out * rate)))
    win = np.hanning(_FRAME).astype(np.float32)

    # Last analysis grain must fit even after a full-width search nudge.
    usable = len(x) - _FRAME - _SEARCH
    n_frames = max(1, usable // hop_in)
    out = np.zeros(n_frames * hop_out + _FRAME, dtype=np.float32)

    delta = 0
    for i in range(n_frames):
        read = i * hop_in + delta
        read = min(max(read, 0), len(x) - _FRAME)
        out[i * hop_out:i * hop_out + _FRAME] += x[read:read + _FRAME] * win

        # What this grain would have flowed into had we not skipped ahead.
        ref_at = read + hop_out
        if ref_at + _FRAME > len(x):
            break
        ref = x[ref_at:ref_at + _FRAME]

        # Where the next grain nominally starts, ± the search window.
        nominal = (i + 1) * hop_in
        lo = max(0, nominal - _SEARCH)
        hi = min(len(x) - _FRAME, nominal + _SEARCH)
        if hi <= lo:
            delta = 0
            continue

        # Correlate every candidate offset against `ref` in one shot: the
        # sliding windows are a stride view, so this is a single matvec
        # rather than a Python loop over ~400 offsets per frame.
        cands = np.lib.stride_tricks.sliding_window_view(x[lo:hi + _FRAME], _FRAME)
        delta = lo + int(np.argmax(cands @ ref)) - nominal

    peak = float(np.max(np.abs(out))) if out.size else 0.0
    if peak > 1.0:                           # overlap-add can nudge past full scale
        out /= peak
    return out


class Stretcher:
    """Incremental `stretch()`: feed input chunks, get output chunks back.

    Each grain contributes exactly `_FRAME/2` finished output samples (Hann
    at 50% overlap), so `feed()` emits whole grains and holds the half-grain
    tail back until the next one arrives to overlap-add onto it. `flush()`
    releases that tail.

    Absolute sample indices are used throughout, with `_origin` tracking how
    much of the input has been trimmed away, so a long sentence doesn't grow
    the buffer without bound.
    """

    def __init__(self, rate: float):
        self.rate = rate
        self.bypass = abs(rate - 1.0) < 0.01
        self._hop_out = _FRAME // 2
        self._hop_in = max(1, int(round(self._hop_out * rate)))
        self._win = np.hanning(_FRAME).astype(np.float32)
        self._buf = np.zeros(0, dtype=np.float32)
        self._origin = 0     # absolute index of _buf[0]
        self._read = 0       # absolute index of the next grain
        self._nominal = 0    # where that grain would sit with no similarity search
        self._tail = np.zeros(self._hop_out, dtype=np.float32)

    def feed(self, audio: np.ndarray) -> np.ndarray:
        if self.bypass:
            return np.ascontiguousarray(audio, dtype=np.float32).reshape(-1)
        x = np.ascontiguousarray(audio, dtype=np.float32).reshape(-1)
        self._buf = np.concatenate([self._buf, x]) if self._buf.size else x
        return self._emit()

    def flush(self) -> np.ndarray:
        """Emit what's left, including the final half-grain tail."""
        if self.bypass:
            return np.zeros(0, dtype=np.float32)
        out = self._emit(final=True)
        tail, self._tail = self._tail, np.zeros(self._hop_out, dtype=np.float32)
        return np.concatenate([out, tail])

    def _end(self) -> int:
        return self._origin + len(self._buf)

    def _at(self, lo: int, length: int) -> np.ndarray:
        i = lo - self._origin
        return self._buf[i:i + length]

    def _emit(self, final: bool = False) -> np.ndarray:
        pieces = []
        while True:
            # Need the grain itself, plus (unless we're finishing) enough
            # lookahead to place the *next* one before committing to this one.
            if self._read + _FRAME > self._end():
                break
            nominal_next = self._nominal + self._hop_in
            lookahead = nominal_next + _SEARCH + _FRAME
            if not final and lookahead > self._end():
                break

            grain = self._at(self._read, _FRAME) * self._win
            pieces.append(self._tail + grain[:self._hop_out])
            self._tail = grain[self._hop_out:].copy()

            self._read = self._next_read(nominal_next)
            self._nominal = nominal_next

            # Everything before the next grain (minus its search slack) is done.
            keep_from = min(self._read, nominal_next - _SEARCH)
            trim = max(0, keep_from - self._origin)
            if trim > _FRAME:
                self._buf = self._buf[trim:]
                self._origin += trim

        return np.concatenate(pieces) if pieces else np.zeros(0, dtype=np.float32)

    def _next_read(self, nominal_next: int) -> int:
        """Offset within ±_SEARCH of `nominal_next` that best continues this grain."""
        ref_at = self._read + self._hop_out
        lo = max(self._origin, nominal_next - _SEARCH)
        hi = min(self._end() - _FRAME, nominal_next + _SEARCH)
        if ref_at + _FRAME > self._end() or hi <= lo:
            return max(lo, min(nominal_next, self._end() - _FRAME))
        ref = self._at(ref_at, _FRAME)
        cands = np.lib.stride_tricks.sliding_window_view(
            self._at(lo, hi - lo + _FRAME), _FRAME)
        return lo + int(np.argmax(cands @ ref))
