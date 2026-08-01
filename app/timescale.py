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
