"""
Speed benchmark for every TTS engine aloud ships or considered.

    .venv/bin/python -m bench.engines              # all engines, one process each
    .venv/bin/python -m bench.engines kokoro ming   # just these

Each engine runs in a fresh subprocess, so load time is measured from a cold
Python and peak memory belongs to that model alone. Per engine:

  load     model weights → ready object (files already downloaded)
  warmup   first synthesis ("Ready."): Metal kernel compilation, caches
  ttfa     time to first audio: the first streamed piece for engines that
           stream, the whole clip for those that don't. This is what you
           feel after pressing the hotkey.
  rtf      synthesis time / audio duration. Below 1.0 means the producer
           outruns playback, so after the first piece speech never stalls.
  peak     MLX peak memory (GPU-resident weights + activations), GB.

Three passages: a short line, one long sentence, and a ~120-word paragraph.
Each is synthesized RUNS times; the median is reported. The paragraph's
audio is saved to bench/out/<engine>.wav for the quality scoring in
bench/score.py. Digits are avoided on purpose: Ming does no number
normalization, and this measures speed, not text front-ends.

Results: bench/results/engines.json (machine-readable) and a table on stdout.
"""

import json
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path

os.environ.setdefault("BLIS_NUM_THREADS", "1")

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "out"
RESULTS = ROOT / "results"
RUNS = 3
SR = 24000

PASSAGES = {
    "short": "Select any text, and it reads it aloud.",
    "sentence": ("The old lighthouse keeper climbed the spiral stairs each evening, "
                 "trimmed the wick by hand, and watched the beam sweep across the "
                 "dark and restless water."),
    "paragraph": (
        "Most of what we read, we read silently, and quickly, and then forget. "
        "Hearing a page read aloud slows it down just enough to notice the "
        "rhythm of a sentence, the place where an argument turns, or the one "
        "word the author clearly chose with care. That is why a good narrator "
        "matters. A flat voice turns a careful essay into a list of facts, "
        "while a natural one carries the meaning along with the words. Can a "
        "small model running on a laptop do that well enough to listen to for "
        "an hour? That is the question these measurements are meant to answer, "
        "one passage at a time, without sending a single word to the cloud."),
}

# Breeze TTS 2 has no preset speakers: it designs a voice from a description,
# and a new description roll gives a new voice. A reader needs the same voice
# on every sentence, so aloud designs each voice ONCE, saves the clip, and
# clones it from then on (see app/engines.py). The benchmark does the same.
BREEZE_REF_TEXT = ("Every evening the library emptied slowly, one reader at a time, "
                   "until only the sound of the clock remained.")
BREEZE_INSTRUCT = ("A warm, clear, articulate woman in her thirties, reading an "
                   "audiobook at a calm and steady pace.")

ENGINES = {
    # name: (description, loader-kind, repo, voice)
    "kokoro":     ("Kokoro-82M v1.0", "kokoro", "mlx-community/Kokoro-82M-bf16", "af_heart"),
    "phonon":     ("Phonon 31M (Gradium)", "phonon", "gradium/phonon-31m-en",
                   "hf://gradium/phonon-voices/voices/nGzMHMPAWGaJFHOo.safetensors"),
    "ming":       ("Ming-3.0-TTS 0.5B", "ming", "mlx-community/Ming-3.0-tts-0.5B-bf16", "US_Emma"),
    "qwen3":      ("Qwen3-TTS 1.7B 8-bit", "qwen3",
                   "mlx-community/Qwen3-TTS-12Hz-1.7B-CustomVoice-8bit", "aiden"),
    "breeze":     ("Breeze TTS 2 (bf16)", "breeze", "mlx-community/Breeze-TTS-2-mlx", "designed"),
    # Quantized locally: python -m mlx_audio.convert -q --q-bits 8 (see app/engines.py)
    "breeze8":    ("Breeze TTS 2 (8-bit)", "breeze",
                   str(Path.home() / "Library/Application Support/aloud/models/Breeze-TTS-2-8bit"),
                   "designed"),
}


# ── One engine, in this process ────────────────────────────────────────────────

def _np(x):
    import numpy as np
    return np.asarray(x, dtype=np.float32).reshape(-1)


def _resample(audio, sr):
    if sr == SR:
        return audio
    from math import gcd
    from scipy.signal import resample_poly
    g = gcd(sr, SR)
    return resample_poly(audio, SR // g, sr // g).astype("float32")


def _breeze_reference(model) -> str:
    """Design the benchmark's Breeze voice once and keep the clip."""
    import soundfile as sf
    ref = OUT / "breeze_reference.wav"
    if not ref.exists():
        chunks = [_np(r.audio) for r in model.generate(
            text=BREEZE_REF_TEXT, instruct=BREEZE_INSTRUCT, cfg_scale=4, seed=7)]
        import numpy as np
        sf.write(ref, np.concatenate(chunks), 24000)
    return str(ref)


def _make_synth(kind: str, repo: str, voice: str):
    """Load the model; return (synth(text, stream) -> iterator of (audio, sr), streams?)."""
    if kind == "kokoro":
        from kokoro_mlx import KokoroTTS
        model = KokoroTTS.from_pretrained()

        def synth(text, stream):
            yield _np(model.generate(text=text, voice=voice, speed=1.0, sample_rate=SR).audio), SR
        return synth, False

    from mlx_audio.tts.utils import load_model
    model = load_model(repo)

    if kind == "qwen3":
        def synth(text, stream):
            for r in model.generate_custom_voice(text=text, speaker=voice, language="English",
                                                 temperature=0.9, stream=stream,
                                                 streaming_interval=1.0):
                yield _np(r.audio), r.sample_rate
        return synth, True

    if kind == "breeze":
        ref = _breeze_reference(model)

        def synth(text, stream):
            for r in model.generate(text=text, ref_audio=ref, ref_text=BREEZE_REF_TEXT,
                                    stream=stream, streaming_interval=0.5):
                yield _np(r.audio), r.sample_rate
        return synth, True

    # ming, phonon: the generic mlx-audio interface
    def synth(text, stream):
        for r in model.generate(text=text, voice=voice, stream=stream, streaming_interval=1.0):
            yield _np(r.audio), r.sample_rate
    return synth, True


def run_one(name: str) -> dict:
    import mlx.core as mx
    import numpy as np
    import soundfile as sf

    desc, kind, repo, voice = ENGINES[name]
    OUT.mkdir(parents=True, exist_ok=True)

    t0 = time.perf_counter()
    synth, streams = _make_synth(kind, repo, voice)
    load_s = time.perf_counter() - t0

    t0 = time.perf_counter()
    for _ in synth("Ready.", False):
        pass
    warmup_s = time.perf_counter() - t0
    mx.reset_peak_memory()

    result = {"engine": name, "model": desc, "repo": repo, "voice": voice,
              "streams": streams, "load_s": round(load_s, 2),
              "warmup_s": round(warmup_s, 2), "passages": {}}

    for label, text in PASSAGES.items():
        runs = []
        for i in range(RUNS):
            pieces, first = [], None
            t0 = time.perf_counter()
            for audio, sr in synth(text, streams):
                if first is None and audio.size:
                    first = time.perf_counter() - t0
                pieces.append(_resample(audio, sr))
            total = time.perf_counter() - t0
            audio = np.concatenate(pieces) if pieces else np.zeros(0, np.float32)
            dur = len(audio) / SR
            runs.append({"ttfa_ms": 1000 * (first or total), "total_s": total,
                         "audio_s": dur, "rtf": total / dur if dur else float("inf")})
            if label == "paragraph" and i == RUNS - 1:
                sf.write(OUT / f"{name}.wav", audio, SR)
        med = {k: statistics.median(r[k] for r in runs) for k in runs[0]}
        result["passages"][label] = {k: round(v, 3) for k, v in med.items()}

    result["peak_gb"] = round(mx.get_peak_memory() / 1e9, 2)
    return result


# ── Driver ─────────────────────────────────────────────────────────────────────

def _table(results: list[dict]) -> str:
    rows = ["| engine | load | warmup | first audio: short / sentence / paragraph | RTF (paragraph) | peak GB |",
            "|---|---:|---:|---|---:|---:|"]
    for r in results:
        if "error" in r:
            rows.append(f"| {r['engine']} | error: {r['error'][:60]} |||||")
            continue
        p = r["passages"]
        ttfa = " / ".join(f"{p[k]['ttfa_ms']:.0f} ms" for k in ("short", "sentence", "paragraph"))
        rows.append(f"| {r['model']} | {r['load_s']:.1f} s | {r['warmup_s']:.1f} s | {ttfa} "
                    f"| {p['paragraph']['rtf']:.3f} | {r['peak_gb']:.2f} |")
    return "\n".join(rows)


def main(argv: list[str]) -> int:
    if argv and argv[0] == "--one":
        print("RESULT " + json.dumps(run_one(argv[1])), flush=True)
        return 0

    names = argv or list(ENGINES)
    results = []
    for name in names:
        print(f"▸ {name} …", flush=True)
        proc = subprocess.run([sys.executable, "-m", "bench.engines", "--one", name],
                              cwd=ROOT.parent, capture_output=True, text=True)
        line = next((l for l in proc.stdout.splitlines() if l.startswith("RESULT ")), None)
        if line is None:
            tail = (proc.stderr or proc.stdout).strip().splitlines()[-3:]
            results.append({"engine": name, "error": " | ".join(tail)})
            print("  failed:", *tail, sep="\n    ")
            continue
        results.append(json.loads(line[7:]))
        print(f"  done", flush=True)

    RESULTS.mkdir(parents=True, exist_ok=True)
    machine = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"],
                             capture_output=True, text=True).stdout.strip()
    path = RESULTS / "engines.json"
    previous = json.loads(path.read_text()) if path.exists() else {}
    merged = {r["engine"]: r for r in previous.get("results", [])}
    merged.update({r["engine"]: r for r in results})
    path.write_text(json.dumps({"machine": machine, "date": time.strftime("%Y-%m-%d"),
                                "runs": RUNS, "passages": PASSAGES,
                                "results": list(merged.values())}, indent=2))
    print()
    print(_table(results))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
