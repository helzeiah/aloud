"""
The speech engines, each a small adapter from one model's API to the same
two calls:

    engine.load()                         -> model
    engine.synth(model, text, voice, stop) -> iterator of float32 mono at SR

Everything here runs on tts's MLX thread (see app/tts.py) — never call these
directly from anywhere else.

Measured on an M5 Pro (bench/engines.py; first audio for one sentence,
real-time factor, peak memory) next to the Artificial Analysis blind-vote
Elo, Dec 2026, which is the best public measure of naturalness:

  breeze  Breeze TTS 2, 8-bit    275 ms   0.49   5.5 GB*  Elo 1232  (#2 open model)
  ming    Ming-3.0-TTS 0.5B     1365 ms   0.26   3.3 GB   Elo 1175  (best open, same-voice board)
  qwen3   Qwen3-TTS 1.7B 8-bit   253 ms   0.26   4.2 GB   Elo  928
  kokoro  Kokoro-82M v1.0        234 ms   0.03   0.4 GB   Elo 1060

* stock model. aloud slims it to 3.1 GB of weights, 3.8 GB for the whole
  app when idle, with bit-identical audio: see _slim_breeze below.

Only Kokoro has a speed knob of its own; the others are re-timed with WSOLA
(app/timescale.py), which needs synthesis to outrun playback: an RTF of 0.49
supports up to ~2× before the player has to pad with silence.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from math import gcd
from pathlib import Path
from typing import Any, Callable, Iterator

import numpy as np

from app import config, timescale

SR = 24000

KOKORO = "kokoro"
QWEN3 = "qwen3"
BREEZE = "breeze"
MING = "ming"

VOICES_DIR = Path(__file__).resolve().parent / "voices"


@dataclass(frozen=True)
class Engine:
    id: str
    name: str
    repo: str
    # True: synth() yields pieces of ONE generation as they're decoded, so
    # the player can merge sentences into large blocks (steadier prosody)
    # without paying for it in time-to-first-audio.
    streams: bool
    # Merge sentences up to this many characters per generation (0 = one
    # sentence at a time). See player._merge_spans.
    block_chars: int
    download_gb: float
    load: Callable[[], Any]
    synth: Callable[[Any, str, str, "threading.Event | None"], Iterator[np.ndarray]]


def _f32(x) -> np.ndarray:
    return np.asarray(x, dtype=np.float32).reshape(-1)


def _resampler(src_sr: int):
    if src_sr == SR:
        return lambda a: a
    from scipy.signal import resample_poly
    g = gcd(src_sr, SR)
    up, down = SR // g, src_sr // g
    return lambda a: resample_poly(a, up, down).astype(np.float32)


def _stretched(pieces: Iterator[np.ndarray], stop) -> Iterator[np.ndarray]:
    """Apply the configured speed to a stream with one stateful Stretcher,
    so grain phase carries across pieces (see app/timescale.py)."""
    stretcher = timescale.Stretcher(float(config.get("speed")))
    for piece in pieces:
        if stop is not None and stop.is_set():
            return
        out = stretcher.feed(piece)
        if out.size:
            yield out
    tail = stretcher.flush()
    if tail.size:
        yield tail


# ── Kokoro-82M ─────────────────────────────────────────────────────────────────

def _kokoro_load():
    from kokoro_mlx import KokoroTTS
    return KokoroTTS.from_pretrained()


def _kokoro_synth(model, text, voice, stop):
    yield _f32(model.generate(text=text, voice=voice, speed=config.get("speed"),
                              sample_rate=SR).audio)


# ── Qwen3-TTS ──────────────────────────────────────────────────────────────────

_QWEN_REPO = "mlx-community/Qwen3-TTS-12Hz-1.7B-CustomVoice-8bit"


def _qwen_repo() -> str:
    return config.get("qwen_model") or _QWEN_REPO


def _qwen_load():
    from mlx_audio.tts.utils import load_model
    return load_model(_qwen_repo())


def _qwen_synth(model, text, voice, stop):
    def pieces():
        for r in model.generate_custom_voice(
                text=text, speaker=voice,
                language=config.get("qwen_language"),
                instruct=config.get("qwen_instruct") or None,
                temperature=float(config.get("qwen_temperature")),
                stream=True, streaming_interval=1.0):
            yield _f32(r.audio)
    return _stretched(pieces(), stop)


# ── Breeze TTS 2 ───────────────────────────────────────────────────────────────
#
# Breeze has no preset speakers. It designs a voice from a description, and
# every roll of the dice is a different person — useless for a reader, which
# needs one voice from the first sentence to the last. So each aloud voice was
# designed ONCE (tools/design_voices.py), and the resulting clip ships in
# app/voices/breeze/. Every generation clones that clip, so the voice is the
# same on every sentence, every read, every machine.
#
# 8-bit, not the bf16 release: the decoder is memory-bound, and halving the
# weights took the real-time factor from 0.76 to 0.49 and first audio from
# 420 ms to 275 ms with no change in word error rate (0.0% on both).

_BREEZE_REPO = "mlx-community/Breeze-TTS-2-mlx-8bit"


def breeze_voices() -> dict:
    path = VOICES_DIR / "breeze" / "voices.json"
    try:
        return json.loads(path.read_text())
    except OSError:
        return {}


def _breeze_load():
    from mlx_audio.tts.utils import load_model
    return _slim_breeze(load_model(_BREEZE_REPO))


# Breeze loads ~1.4 GB that reading never needs. Each cut below leaves the
# audio bit-identical (same seed, same samples), which is what makes them
# safe to take silently:
#   - embed_text_tokens (0.55 GB): a text-embedding table generate() never
#     reads; text goes through text_encoder instead.
#   - the codec's encoder (0.23 GB): only used to turn the reference clip
#     into codes. The voices are fixed files, so encode each once at load
#     and keep the codes (also saves that encode on every read).
#   - text_encoder.embed_tokens (0.60 GB): a 262k-row vocabulary table, of
#     which English touches a few thousand rows. Read rows straight from the
#     memory-mapped checkpoint instead; pages that are read are clean and
#     file-backed, so they don't count against the app and macOS can drop
#     them at will.
def _slim_breeze(model):
    import mlx.core as mx

    if "embed_text_tokens" in model:
        delattr(model, "embed_text_tokens")

    codes = {}
    for spec in breeze_voices().values():
        ref = str(VOICES_DIR / "breeze" / spec["file"])
        codes[ref] = model._encode_reference(ref)
        mx.eval(codes[ref])

    def encoded(ref_audio):
        try:
            return codes[str(ref_audio)]
        except KeyError:
            raise ValueError(f"not a shipped Breeze voice: {ref_audio}") from None

    model._encode_reference = encoded
    codec = model.audio_tokenizer
    if "encoder_model" in codec:
        del codec["encoder_model"]
        object.__setattr__(codec, "encoder_model", None)

    rows = _disk_rows(model.text_encoder.embed_tokens)
    if rows is not None:
        model.text_encoder.embed_tokens = rows
    return model


def _disk_rows(embedding):
    """A drop-in for Breeze's _TextEmbedding that reads rows from disk.

    Returns None (keep the in-memory table) if the checkpoint isn't laid out
    as expected, so an upstream format change costs memory, not a crash.
    """
    import struct

    import mlx.core as mx
    import mlx.nn as nn
    from huggingface_hub import try_to_load_from_cache

    path = try_to_load_from_cache(_BREEZE_REPO, "model.safetensors")
    if not isinstance(path, str):
        return None
    with open(path, "rb") as f:
        header_len = struct.unpack("<Q", f.read(8))[0]
        entry = json.loads(f.read(header_len)).get("text_encoder.embed_tokens.weight")
    shape = tuple(embedding.weight.shape)
    if (not entry or entry["dtype"] != "BF16" or tuple(entry["shape"]) != shape
            or embedding.weight.dtype != mx.bfloat16):
        return None
    table = np.memmap(path, dtype=np.uint16, mode="r", shape=shape,
                      offset=8 + header_len + entry["data_offsets"][0])

    # Pass values in rather than closing over `embedding`: a closure would
    # keep the old module, and with it the very table this replaces, alive.
    class DiskRows(nn.Module):
        def __init__(self, table, eoi_embedding, eoi_token_index):
            super().__init__()
            self.eoi_embedding = eoi_embedding
            self.eoi_token_index = eoi_token_index
            self._table = table
            self._scale = table.shape[-1] ** 0.5

        def __call__(self, input_ids):
            picked = self._table[np.asarray(input_ids)]
            embeds = mx.array(np.ascontiguousarray(picked)).view(mx.bfloat16) * self._scale
            return mx.where((input_ids == self.eoi_token_index)[..., None],
                            self.eoi_embedding, embeds)

    return DiskRows(table, embedding.eoi_embedding, embedding.eoi_token_index)


def _breeze_synth(model, text, voice, stop):
    voices = breeze_voices()
    spec = voices.get(voice) or next(iter(voices.values()))
    ref = VOICES_DIR / "breeze" / spec["file"]

    def pieces():
        for r in model.generate(
                text=text, ref_audio=str(ref), ref_text=spec["text"],
                temperature=float(config.get("breeze_temperature")),
                # ~2 minutes of audio: far above any block the player sends,
                # so a long block is never cut off mid-word.
                max_tokens=1500, split_pattern=None,
                stream=True, streaming_interval=0.5):
            if stop is not None and stop.is_set():
                return
            yield _f32(r.audio)
    return _stretched(pieces(), stop)


# ── Ming-3.0-TTS ───────────────────────────────────────────────────────────────
#
# 44.1 kHz output, resampled to the player's 24 kHz. It streams per text
# fragment (~24 words) rather than per decoded frame, so first audio is the
# first fragment's whole synthesis time. It also reads digits literally
# ("2026" → "two zero two six"), hence app/textnorm.

_MING_REPO = "mlx-community/Ming-3.0-tts-0.5B-bf16"


def _ming_load():
    from mlx_audio.tts.utils import load_model
    return load_model(_MING_REPO)


def _ming_synth(model, text, voice, stop):
    from app.textnorm import spell_numbers

    def pieces():
        resample = None
        for r in model.generate(text=spell_numbers(text), voice=voice,
                                stream=True, streaming_interval=1.0):
            if stop is not None and stop.is_set():
                return
            if resample is None:
                resample = _resampler(r.sample_rate)
            yield resample(_f32(r.audio))
    return _stretched(pieces(), stop)


ENGINES: dict[str, Engine] = {
    BREEZE: Engine(BREEZE, "Breeze TTS 2", _BREEZE_REPO, streams=True, block_chars=500,
                   download_gb=4.4, load=_breeze_load, synth=_breeze_synth),
    MING:   Engine(MING, "Ming-3.0", _MING_REPO, streams=True, block_chars=600,
                   download_gb=3.0, load=_ming_load, synth=_ming_synth),
    QWEN3:  Engine(QWEN3, "Qwen3-TTS", _QWEN_REPO, streams=True, block_chars=700,
                   download_gb=3.1, load=_qwen_load, synth=_qwen_synth),
    KOKORO: Engine(KOKORO, "Kokoro", "mlx-community/Kokoro-82M-bf16", streams=False,
                   block_chars=0, download_gb=0.4, load=_kokoro_load, synth=_kokoro_synth),
}


def repo_for(engine_id: str) -> str:
    return _qwen_repo() if engine_id == QWEN3 else ENGINES[engine_id].repo

