<p align="center"><img src="macos/resources/AppIcon-1024.png" width="128" alt="aloud icon"></p>

# aloud

Select text anywhere on your Mac, press **⌃⇧R**, and hear it read aloud in a
natural voice. Everything runs on your machine — the model, the synthesis, the
audio — so it works on a plane, and nothing you read ever leaves the laptop.

It lives in the menu bar, starts speaking in about a quarter of a second, and
highlights each word as it's spoken, in the app you're reading from.

```
⌃⇧R  read the selection      ⌃⇧.  stop
```

<br>

## What it does

- **Reads anything you can select.** Word, Safari, Chrome, Preview, Notes, a
  terminal, a PDF — if you can highlight it, it can read it. With nothing
  selected, it reads from the cursor onward.
- **Four engines, 60 voices**, all running locally on the GPU through
  [MLX](https://github.com/ml-explore/mlx). The default,
  [Breeze TTS 2](https://huggingface.co/mlx-community/Breeze-TTS-2-mlx-8bit),
  is the second-best open-weight model in blind listening tests.
- **Shows in the Dynamic Island** while it reads: progress, the current
  sentence, and pause / skip / stop.
- **Highlights the word being spoken**, painted over the original text in the
  source app. Where that isn't possible, a floating caption panel takes over.
- **Fully offline.** One download the first time, nothing after that.
- **Variable speed** from 0.8× to 2×, pitch intact.
- **A proper Mac app**: menu bar icon that follows the voice, a settings
  window with voice previews, rebindable shortcuts, opens at login.

<br>

## Requirements

- Apple Silicon Mac (M1 or later)
- macOS 14+ (the Dynamic Island needs macOS 27.3 and a Mac that has one)
- To build: [uv](https://docs.astral.sh/uv/) and the Xcode command line tools

<br>

## Install

```bash
git clone https://github.com/helzeiah/aloud.git
cd aloud
bash macos/make-signing-identity.sh   # once: a local signing identity
bash macos/build.sh --install         # builds aloud.app into /Applications
```

The build is self-contained: `aloud.app` carries its own Python and every
dependency (about 1 GB), so nothing else on your system is touched. The
signing identity is optional, but without it macOS treats every rebuild as a
new app and asks for Accessibility again.

The first launch downloads the default voice model (4.4 GB) in the
background; the menu says so while it does. aloud registers itself as a login
item, so it's there after every restart.

**One-time permission:** aloud needs Accessibility access to read your
selection and hear the shortcut. Turn it on in *System Settings → Privacy &
Security → Accessibility*. No relaunch needed: the shortcuts start working the
moment you flip the switch.

For development, run it from a virtualenv instead:

```bash
uv venv --python 3.13 && uv pip install -r requirements.txt
.venv/bin/python -m app.main
```

<br>

## Voices

Pick one from **Voice** in the menu bar, or preview them all in *Settings →
Voices*. The engine follows the voice, and switching loads it in the
background.

| engine | first audio | real-time factor | memory | naturalness (Elo) |
|---|---:|---:|---:|---:|
| **Breeze TTS 2** (default), 5 voices | 275 ms | 0.49 | 3.3 GB | 1232 |
| Ming-3.0, 5 voices | 1.4 s | 0.26 | 3.3 GB | 1175 |
| Kokoro-82M, 41 voices | 234 ms | 0.03 | 0.4 GB | 1060 |
| Qwen3-TTS 1.7B, 9 voices | 253 ms | 0.26 | 4.2 GB | 928 |

*First audio for one sentence and real-time factor measured on an M5 Pro
(`bench/engines.py`, median of 3). Elo is the
[Artificial Analysis](https://artificialanalysis.ai/text-to-speech/leaderboard)
blind-vote leaderboard, Dec 2026.* Every engine transcribes back word-perfect
or nearly (0–0.9% word error rate through Whisper, `bench/score.py`).

Breeze's five voices are designed rather than built in: `tools/design_voices.py`
generates each from a description, keeps the first seed that transcribes
exactly and lands in the right pitch range, and the app clones from that clip.

<br>

## Configuration

Everything in the menu and settings window is saved to
`~/.config/aloud/config.json`:

```json
{
  "voice": "breeze:ava",
  "speed": 1.1,
  "hotkey_read": "<ctrl>+<shift>+r",
  "hotkey_stop": "<ctrl>+<shift>+.",
  "captions": true,
  "island": true
}
```

A few keys aren't in the UI:

| key | what it does |
|---|---|
| `breeze_temperature` | sampling temperature for Breeze; `0.9` is the default |
| `qwen_model` | swap in `mlx-community/Qwen3-TTS-12Hz-0.6B-CustomVoice-4bit` to halve Qwen3's memory |
| `qwen_language` | the language of the text you're reading (Qwen3's speakers are cross-lingual) |
| `qwen_instruct` | free-form style direction, e.g. `"Read calmly, like an audiobook narrator"` |
| `qwen_temperature` | `0.6` decodes near-greedily, so a re-read sounds identical |

<br>

## How it works

```
hotkey (CGEventTap)
      │
      ▼
   capture ──► Accessibility API (~3 ms) or synthetic ⌘C + pasteboard (~90 ms)
      │
      ▼
    split  ──► sentence spans, soft wraps rejoined
      │
      ▼
     tts   ──► the chosen engine on the MLX thread ──► streamed audio pieces
      │                                                     │
      ▼                                                     ▼
   player  ──► producer/consumer, synthesizes N+1 while N plays
      │
      ├──► Core Audio (chunked writes, warm stream reuse)
      ├──► highlighter ──► in-place word highlights, or the caption panel
      └──► Dynamic Island (a Live Activity) and the menu bar waveform
```

A few things that turned out to matter:

**Streaming beats splitting.** The obvious way to cut the wait on a long
sentence is to break it at a comma and synthesize the first half. But an
autoregressive model re-derives its prosody on every call, so the break is
audible as a reset. Streaming one generation in short pieces gets the first
audio out in under 0.3 s *and* keeps the prosody identical to the unstreamed
call, because it is the same call.

**Bigger blocks keep the voice steady.** For the same reason, synthesizing
sentence by sentence makes the pitch wander between them — 33.6 Hz of mean
drift across a paragraph, versus 11.8 Hz when the paragraph is one generation.
Sentences are grouped into ~500–700-character blocks before synthesis.

**Half the memory, same samples.** Stock, Breeze left the app at 6.7 GB. It
now idles at 3.3 GB: an embedding table the model never reads is dropped, the
reference voices are encoded once so the codec's encoder can go, the 262k-row
vocabulary is read from the memory-mapped checkpoint instead of copied into
GPU memory, and MLX's buffer cache is capped and cleared when idle.
`tests/breeze_slim.py` checks the audio is bit-identical before and after.

**The audio stream must never underrun.** After an underrun, PortAudio eats
the beginning of the next write, which sounds like the first letter of a
sentence getting clipped. The player writes silence whenever the synthesizer
falls behind, and keeps the output stream open between reads so consecutive
reads start in under 10 ms.

**MLX hates short-lived threads.** MLX keeps a thread-local compiler cache
whose destructor frees Python objects without holding the GIL, so a thread
that runs inference once and then exits crashes the process. Every MLX call
runs on one permanent daemon thread that never exits.

`CLAUDE.md` in the repo has the long version, including the two segfaults and
the three ways overlapping reads used to deadlock.

<br>

## Layout

```
app/
  main.py         entry point, single-instance lock, wiring
  hotkeys.py      global hotkeys via a raw Quartz event tap
  capture.py      selection capture (Accessibility API → clipboard fallback)
  split.py        sentence splitting
  engines.py      the four engines behind one interface (+ Breeze's memory cuts)
  tts.py          loading and synthesis, all on one MLX thread
  player.py       producer/consumer playback, warm Core Audio stream
  timescale.py    WSOLA time-stretch (speed without pitch shift)
  textnorm.py     numbers to words, for engines that read digits literally
  highlighter.py  picks a highlighting strategy per sentence
  inplace.py      word highlights painted over the source app
  overlay.py      floating caption panel fallback
  island.py       the Dynamic Island Live Activity
  menubar.py      the menu bar UI
  icons.py        the menu bar mark, drawn in code
  settings.py     the settings window
  login.py        open-at-login (SMAppService)
  voices/         Breeze reference clips and voice previews
macos/            the app bundle: launcher, build script, icon, Live Activity
bench/            speed, memory and intelligibility benchmarks
tests/            headless engine stress test, memory-cut regression test
tools/            voice design and preview generation
preempt_test.py   overlapping-reads regression test
prototype.py      the original single-file version, kept for reference
benchmark.py      MLX vs. torch timings from v1
```

<br>

## Acknowledgements

[Breeze TTS 2](https://huggingface.co/mlx-community/Breeze-TTS-2-mlx-8bit)
(BreezeBlue research and non-commercial license — fine for personal use, not
for a commercial product),
[Ming-3.0-TTS](https://huggingface.co/mlx-community/Ming-3.0-tts-0.5B-bf16) (MIT),
[Kokoro-82M](https://huggingface.co/hexgrad/Kokoro-82M) (Apache 2.0),
[Qwen3-TTS](https://huggingface.co/Qwen) (Apache 2.0),
[mlx-audio](https://github.com/Blaizzy/mlx-audio),
[MLX](https://github.com/ml-explore/mlx), and
[rumps](https://github.com/jaredks/rumps) for the menu bar.

aloud itself is MIT licensed.
