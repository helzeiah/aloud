"""
Benchmark: kokoro (PyTorch) vs kokoro-mlx (Apple Silicon MLX)

Measures:
  - Model load time (cold start)
  - First synthesis latency (first call after load)
  - Warm synthesis latency (subsequent calls, averaged)
  - Real-time factor (synthesis time / audio duration)

Usage:
  python benchmark.py                  # run both backends
  python benchmark.py --backend kokoro # run one backend only
  python benchmark.py --backend mlx
"""

import argparse
import time
import numpy as np
import sounddevice as sd

VOICES = ["af_heart"]
TEST_SENTENCES = [
    "Hello, this is a quick test.",
    "The quick brown fox jumps over the lazy dog.",
    "Artificial intelligence is transforming how we interact with computers every single day.",
]
SAMPLE_RATE = 24000
WARM_RUNS = 3


def play_audio(audio: np.ndarray, sample_rate: int = SAMPLE_RATE):
    sd.play(audio, sample_rate)
    sd.wait()


def synthesize_kokoro(pipeline, text: str, voice: str) -> tuple[np.ndarray, float]:
    """Returns (audio_array, elapsed_seconds)."""
    t0 = time.perf_counter()
    chunks = []
    for _, _, audio in pipeline(text, voice=voice):
        chunks.append(audio)
    elapsed = time.perf_counter() - t0
    return np.concatenate(chunks), elapsed


def synthesize_mlx(tts, text: str, voice: str) -> tuple[np.ndarray, float]:
    """Returns (audio_array, elapsed_seconds)."""
    t0 = time.perf_counter()
    result = tts.generate(text=text, voice=voice, sample_rate=SAMPLE_RATE)
    elapsed = time.perf_counter() - t0
    return result.audio, elapsed


def audio_duration(audio: np.ndarray, sample_rate: int = SAMPLE_RATE) -> float:
    return len(audio) / sample_rate


def print_results(label: str, load_time: float, runs: list[tuple[str, float, float]]):
    print(f"\n{'='*60}")
    print(f"  {label}")
    print(f"{'='*60}")
    print(f"  Model load time : {load_time*1000:.0f} ms")
    print()
    for sentence, synth_time, audio_dur in runs:
        rtf = synth_time / audio_dur
        tag = "(first)" if runs.index((sentence, synth_time, audio_dur)) == 0 else f"(warm {runs.index((sentence, synth_time, audio_dur))})"
        print(f"  {tag}")
        print(f"    Text          : \"{sentence[:50]}\"")
        print(f"    Synth time    : {synth_time*1000:.0f} ms")
        print(f"    Audio length  : {audio_dur*1000:.0f} ms")
        print(f"    RTF           : {rtf:.3f}  ({'faster' if rtf < 1 else 'slower'} than real-time)")
        print()
    warm = [s for _, s, _ in runs[1:]]
    if warm:
        print(f"  Avg warm synth  : {sum(warm)/len(warm)*1000:.0f} ms")
    print(f"{'='*60}")


def run_kokoro(voice: str, play: bool):
    print("\n[kokoro] Loading model...", flush=True)
    t0 = time.perf_counter()
    from kokoro import KPipeline
    pipeline = KPipeline(lang_code='a')
    load_time = time.perf_counter() - t0
    print(f"[kokoro] Loaded in {load_time*1000:.0f} ms", flush=True)

    runs = []
    sentences = [TEST_SENTENCES[0]] + TEST_SENTENCES[:WARM_RUNS]
    for i, sentence in enumerate(sentences):
        tag = "first" if i == 0 else f"warm {i}"
        print(f"[kokoro] Synthesizing ({tag})...", flush=True)
        audio, elapsed = synthesize_kokoro(pipeline, sentence, voice)
        dur = audio_duration(audio)
        runs.append((sentence, elapsed, dur))
        print(f"[kokoro] Done: {elapsed*1000:.0f} ms for {dur*1000:.0f} ms of audio", flush=True)
        if play and i == 0:
            print("[kokoro] Playing audio...", flush=True)
            play_audio(audio)

    print_results("kokoro (PyTorch)", load_time, runs)
    return load_time, runs


def run_mlx(voice: str, play: bool):
    print("\n[kokoro-mlx] Loading model...", flush=True)
    t0 = time.perf_counter()
    from kokoro_mlx import KokoroTTS
    tts = KokoroTTS.from_pretrained()
    load_time = time.perf_counter() - t0
    print(f"[kokoro-mlx] Loaded in {load_time*1000:.0f} ms", flush=True)

    runs = []
    sentences = [TEST_SENTENCES[0]] + TEST_SENTENCES[:WARM_RUNS]
    for i, sentence in enumerate(sentences):
        tag = "first" if i == 0 else f"warm {i}"
        print(f"[kokoro-mlx] Synthesizing ({tag})...", flush=True)
        audio, elapsed = synthesize_mlx(tts, sentence, voice)
        dur = audio_duration(audio)
        runs.append((sentence, elapsed, dur))
        print(f"[kokoro-mlx] Done: {elapsed*1000:.0f} ms for {dur*1000:.0f} ms of audio", flush=True)
        if play and i == 0:
            print("[kokoro-mlx] Playing audio...", flush=True)
            play_audio(audio)

    print_results("kokoro-mlx (Apple MLX)", load_time, runs)
    return load_time, runs


def compare(kokoro_runs, mlx_runs):
    print(f"\n{'='*60}")
    print("  COMPARISON  (warm avg)")
    print(f"{'='*60}")
    k_warm = sum(s for _, s, _ in kokoro_runs[1:]) / max(len(kokoro_runs) - 1, 1)
    m_warm = sum(s for _, s, _ in mlx_runs[1:]) / max(len(mlx_runs) - 1, 1)
    faster = "kokoro-mlx" if m_warm < k_warm else "kokoro"
    ratio = max(k_warm, m_warm) / min(k_warm, m_warm)
    print(f"  kokoro avg  : {k_warm*1000:.0f} ms")
    print(f"  mlx avg     : {m_warm*1000:.0f} ms")
    print(f"  Winner      : {faster} ({ratio:.1f}x faster)")
    print(f"{'='*60}\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--backend", choices=["kokoro", "mlx", "both"], default="both")
    parser.add_argument("--voice", default="af_heart")
    parser.add_argument("--play", action="store_true", help="Play first synthesis result")
    args = parser.parse_args()

    kokoro_runs = mlx_runs = None

    if args.backend in ("kokoro", "both"):
        _, kokoro_runs = run_kokoro(args.voice, args.play)

    if args.backend in ("mlx", "both"):
        _, mlx_runs = run_mlx(args.voice, args.play)

    if kokoro_runs and mlx_runs:
        compare(kokoro_runs, mlx_runs)


if __name__ == "__main__":
    main()
