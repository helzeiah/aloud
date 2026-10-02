# aloud

Select text anywhere on your Mac, press **⌃⇧R**, and hear it read aloud in a
natural voice. Everything runs on your machine — the model, the synthesis, the
audio — so it works on a plane, and nothing you read ever leaves the laptop.

It lives in the menu bar, starts speaking in about half a second, and
highlights each word as it's spoken, in the app you're reading from.

```
⌃⇧R  read the selection      ⌃⇧.  stop
```

<br>

## What it does

- **Reads anything you can select.** Word, Safari, Chrome, Preview, Notes, a
  terminal, a PDF — if you can highlight it, it can read it.
- **Two voices engines, 50 voices.** [Kokoro-82M](https://huggingface.co/hexgrad/Kokoro-82M)
  for speed (225 ms to the first word, 0.33 GB of RAM) or
  [Qwen3-TTS](https://huggingface.co/Qwen) for naturalness (a 1.7B
  autoregressive model, noticeably better prosody).
- **Highlights the word being spoken**, painted over the original text in the
  source app. Where that isn't possible, a floating caption panel takes over.
- **Fully offline.** One download the first time, nothing after that.
- **Variable speed** from 0.8× to 2×, pitch intact.
- **Rebindable hotkeys**, a settings window, and start-at-login.

<br>

## Requirements

- Apple Silicon Mac (M1 or later) — the models run on the GPU through
  [MLX](https://github.com/ml-explore/mlx)
- macOS 13+
- Python 3.12+

<br>

## Install

```bash
git clone https://github.com/helzeiah/aloud.git
cd aloud
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

Then start it:

```bash
.venv/bin/python -m app.main
```

A book icon appears in the menu bar. The first launch downloads the voice
model (~330 MB for Kokoro) and takes a few seconds; after that, startup is
instant and the model loads in the background.

**One-time permission:** macOS will ask for Accessibility access — this is how
the app reads your selection and listens for the hotkey. Grant it in *System
Settings → Privacy & Security → Accessibility*, then relaunch. The app shows a
⚠️ row in its menu until this is done.

To launch it by double-clicking instead, use the included `aloud.app` bundle
(it just starts the same thing detached). Opening it again while it's running
brings up the settings window.

<br>

## Using it

| | |
|---|---|
| **⌃⇧R** | read the current selection |
| **⌃⇧.** | stop |
| menu bar icon | voice, speed, highlighting, shortcuts, settings |

Press ⌃⇧R again while it's speaking and it drops what it's reading and starts
on the new selection. With nothing selected, it reads from the cursor onward.

Both shortcuts are rebindable from *Shortcuts* in the menu — pick the row and
press the combination you want.

<br>

## Voices

Pick one from **Voice** in the menu bar. The engine follows the voice, so
choosing a Qwen3 speaker switches engines and loads it in the background (the
menu says *Downloading…* during the first ~2 GB fetch).

| | Kokoro-82M | Qwen3-TTS 1.7B |
|---|---|---|
| time to first word | 225 ms | 1.3 s |
| real-time factor | 0.085 | 0.48 |
| memory resident | 0.33 GB | 3.1 GB |
| voices | 41 | 9 |
| speed control | native | WSOLA time-stretch |

*Measured on an M3 Pro (18 GB).* Kokoro is the default: only the time to the
first word is actually visible to you, and a real-time factor under 1 means
synthesis stays ahead of playback from the second sentence on. Qwen3 is worth
the wait when you're going to listen for a while.

<br>

## Configuration

Everything in the menu is saved to `~/.config/aloud/config.json`:

```json
{
  "voice": "kokoro:af_heart",
  "speed": 1.1,
  "hotkey_read": "<ctrl>+<shift>+r",
  "hotkey_stop": "<ctrl>+<shift>+.",
  "captions": true
}
```

Four Qwen3-only keys aren't in the UI and can be set in that file:

| key | what it does |
|---|---|
| `qwen_model` | swap in `mlx-community/Qwen3-TTS-12Hz-0.6B-CustomVoice-4bit` to halve the memory |
| `qwen_language` | the language of the text you're reading (the speakers are cross-lingual) |
| `qwen_instruct` | free-form style direction, e.g. `"Read calmly, like an audiobook narrator"` |
| `qwen_temperature` | `0.9` is the model default; `0.6` decodes near-greedily, so a re-read sounds identical |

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
     tts   ──► Kokoro or Qwen3 on the MLX thread ──► streamed audio pieces
      │                                                     │
      ▼                                                     ▼
   player  ──► producer/consumer, synthesizes N+1 while N plays
      │
      ├──► Core Audio (chunked writes, warm stream reuse)
      └──► highlighter ──► in-place word highlights, or the caption panel
```

A few things that turned out to matter:

**Streaming beats splitting.** The obvious way to cut the wait on a long
sentence is to break it at a comma and synthesize the first half. But an
autoregressive model re-derives its prosody on every call, so the break is
audible as a reset. Streaming one generation in ~1 s pieces gets the first
audio out in 0.55 s instead of 6.9 s *and* keeps the prosody identical to the
unstreamed call, because it is the same call.

**Bigger blocks keep the voice steady.** For the same reason, synthesizing
sentence by sentence makes Qwen3's pitch wander between them — 33.6 Hz of mean
drift across a paragraph, versus 11.8 Hz when the paragraph is one generation.
Sentences are grouped into ~700-character blocks before synthesis.

**The audio stream must never underrun.** After an underrun, PortAudio eats
the beginning of the next write, which sounds like the first letter of a
sentence getting clipped. The player writes silence whenever the synthesizer
falls behind, and keeps the output stream open between reads so consecutive
reads start in under 10 ms instead of paying 40–150 ms (or ~3 s for cold
AirPods) to reopen the device.

**MLX hates short-lived threads.** MLX keeps a thread-local compiler cache
whose destructor frees Python objects without holding the GIL, so a thread
that runs inference once and then exits crashes the process from
`_pthread_tsd_cleanup`. Every MLX call — load, warmup, synthesis — runs on one
permanent daemon thread that never exits.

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
  tts.py          both engines behind one interface, on one MLX thread
  player.py       producer/consumer playback, warm Core Audio stream
  timescale.py    WSOLA time-stretch (speed without pitch shift)
  highlighter.py  picks a highlighting strategy per sentence
  inplace.py      word highlights painted over the source app
  overlay.py      floating caption panel fallback
  menubar.py      the menu bar UI
  settings.py     settings window
  icons.py        SF Symbol icons
aloud.app/        double-clickable launcher
prototype.py      the original single-file version, kept for reference
benchmark.py      MLX vs. torch timings
```

<br>

## Acknowledgements

[Kokoro-82M](https://huggingface.co/hexgrad/Kokoro-82M) (Apache 2.0),
[Qwen3-TTS](https://huggingface.co/Qwen) (Apache 2.0),
[MLX](https://github.com/ml-explore/mlx), and
[rumps](https://github.com/jaredks/rumps) for the menu bar.

MIT licensed.
