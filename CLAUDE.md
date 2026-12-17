# aloud — macOS menu bar text-to-speech app

Select text anywhere, press ⌃⇧R, hear it read aloud by local AI TTS (four
engines, Breeze TTS 2 by default, all via MLX on Apple Silicon). No internet
needed after first run.

## Run
- The app: `bash macos/build.sh --install` builds the self-contained
  build/aloud.app (embedded CPython 3.13 + every dependency, ~1 GB, ~20 s)
  into /Applications and relaunches it. `build/aloud.app/Contents/MacOS/aloud
  --selftest` imports everything and synthesizes once without the UI.
- Development: `.venv/bin/python -m app.main` (single-instance lock: quit the
  installed app first).
- Accessibility is granted per identity. The app is signed with the local
  "aloud Local Code Signing" identity (macos/make-signing-identity.sh, its own
  keychain under ~/.config/aloud/signing), so the grant survives rebuilds;
  a terminal run needs its own grant. Until granted the menu header shows a
  warning and an "Allow in Accessibility Settings…" row; hotkeys start the
  moment it's granted (main.py polls AXIsProcessTrusted), no relaunch.
- Logs: `~/Library/Logs/aloud.log` (boot.py redirects stdout/stderr there).

## Architecture (app/)
- `main.py` — entry point. Sets `BLIS_NUM_THREADS=1` **before any imports**
  (see "segfault" below). Menu bar appears instantly; the ~4s model load runs
  on a background thread. Single-instance via fcntl lock. All UI mutations
  from worker threads go through `AppHelper.callAfter` (rumps/AppKit is not
  thread-safe; `rumps.Timer` started off-main never fires).
- `hotkeys.py` — global hotkeys via a raw Quartz CGEventTap (not pynput).
  Matched events are **consumed**, so ⌃⇧R doesn't also hit the frontmost
  app's binding (Chrome hard-reload used to eat the selection). Also does
  press-to-capture for rebinding. Keymaps are built by translating keycodes
  through the active layout using a PRIVATE CGEventSource — a None source
  consults session modifier state, which can hold latched modifiers (e.g.
  from synthetic events); then every keycode translates to a control char,
  no binding parses, and hotkeys are silently dead. Zeroing event flags is
  not sufficient.
- `capture.py` — priority: AX selected text (~3ms native apps) → AX
  read-from-cursor (element value + selected-text-range when nothing is
  selected) → synthetic Cmd+C + NSPasteboard changeCount polling (~80-100ms,
  Chrome/Safari). A copy only counts if changeCount actually changed —
  never read stale clipboard content. Returns Capture(text, element, base):
  the AX element and UTF-16 offset let the highlighter map words back to
  screen positions.
- `split.py` — regex sentence splitter (replaced spaCy, see below). Only
  blank lines and list markers end a block; a bare newline is a soft wrap
  (PDF/e-reader copy-paste breaks lines mid-sentence, and splitting there
  read fragments like "...deemed the" with full-stop prosody). Sentence
  spans may therefore span newlines; consumers re-join them word by word.
  `is_hard_break()` is the shared paragraph test, also used by player.
- `tts.py` — two interchangeable engines behind one interface, both on
  Apple MLX (Metal GPU, no torch in the runtime path). `kokoro` =
  Kokoro-82M **v1.0** via kokoro-mlx (`mlx-community/Kokoro-82M-bf16`);
  language is inferred from the voice prefix, so no `language=` is passed.
  `qwen3` = Qwen3-TTS CustomVoice 1.7B via mlx-audio. Voices are namespaced
  `engine:name`; bare names mean Kokoro (pre-1.2 configs). `generate()` and
  engine loading share one process-wide RLock. Only one engine stays
  resident — switching drops the other and calls `mx.clear_cache()`.
  `stream()` yields pieces of one generation (Qwen3 only, per
  `supports_stream()`); the generator body runs on the MLX thread and pieces
  cross to the caller as numpy through a bounded queue. Pass the request's
  stop Event or an abandoned request wedges the MLX thread on a queue nobody
  drains.
- `timescale.py` — WSOLA time-stretch. Kokoro re-times natively via
  `speed=`; Qwen3-TTS has no speed knob at all, so the Speed menu would be
  dead for it. Resampling would shift pitch, hence overlap-add with a
  similarity search instead. `Stretcher` is the incremental form used for
  streamed audio: grain phase and the overlap tail carry across pieces.
  Stretching each piece independently restarts the phase and clicks.
- `player.py` — one permanent worker thread; each request carries its own
  stop Event so a new request can't race the old producer. Sentence N+1 is
  synthesized while N plays (producer-consumer, gap-free). Queue items are
  `_Piece`: a whole sentence, or one streamed piece of one. Only the piece
  that opens a sentence carries `words` (so the sentence is announced once),
  and fades apply only at real sentence edges — fading every piece would dip
  wherever the synthesizer happened to break. The closing fade needs the
  last samples, which are only known when the stream ends, so produce()
  holds back exactly one fade's worth (10 ms); holding back a whole piece
  would delay first audio until the second piece was ready. The stream is
  kept warm between requests (idle-close after 60 s) so consecutive reads
  in a session reuse the already-open CoreAudio stream and start in < 10 ms
  instead of paying a fresh-open cost every time (~40-150 ms warm device,
  ~3 s AirPods cold). The 200 ms silence lead-in (absorbs the amp wake
  transient) is written only on genuine fresh opens — reusing a warm stream
  skips it because the amp is already awake. 10 ms fades on each sentence
  kill boundary clicks. Stream open runs concurrently with the synth thread
  (background thread) so Bluetooth wake (~3 s) overlaps synthesis (~0.5 s)
  instead of serializing. Chunked writes give a sample-accurate playhead
  for per-word callbacks. The stream must never underrun mid-request: after
  an underrun PortAudio swallows the start of the next write (clips the
  first phoneme — was audible as "first letter cut off" on long sentences).
  Gap-filler silence is fed whenever the synthesizer falls behind. After
  stop(), the dead stream is closed and no background thread is started —
  the audio device is still warm (was playing moments ago), so the next
  read reopens in ~40-150 ms rather than the ~3 s cold cost. Device-follow: `_refresh_devices()` + device
  name comparison before reuse detects AirPods/speaker switches; mismatched
  device closes the cached stream and opens on the new one. `_open_stream()`
  additionally retries with a reinit if opening still fails (-9986). Timing
  is logged as "request→audible N ms (stream: reused|fresh)" — measured
  from player.request() to the moment first non-silence audio reaches the
  stream.
  Controls: `pause()`/`resume()`/`toggle_pause()` fade out over 10 ms and
  then keep writing silence (never stop writing: an underrun clips the next
  phoneme), and fade back in. A paused read still fills the producer queue,
  and then holds the MLX thread until resume or stop. `skip(±1)` is a new
  request for the rest of the text that shares the read's `_Session`, so it
  goes through the normal preemption path (all three deadlock guards apply).
  Previous restarts the current sentence once more than 2 s of it has
  played. A skip opens a fresh stream, because the old request still owns
  the warm one: ~0.6 s. `state()` gives "idle"/"playing"/"paused";
  `level()` is a 0..1 smoothed RMS for the menu bar. `add_listener(fn)`
  receives start/sentence/pause/resume/end/replaced/stop events with
  sentence N of M, elapsed, remaining and progress. Sentence position
  inside a streamed Qwen3 block is estimated from a characters-per-second
  rate measured as the read goes.
- `island.py` — the Dynamic Island Live Activity. See "Dynamic Island" below.
- `highlighter.py` — coordinator thread for speech highlighting. Per
  sentence picks in-place highlighting when possible, else the caption
  panel. Owns all AX geometry queries on its own thread (they take tens of
  ms in Word and must NEVER run in the player's audio write loop — that
  starved the stream and lagged highlights ~1s). Coalesces backlogged word
  events. Toggle: menu "Highlight While Speaking" / config key `captions`.
- `inplace.py` — paints yellow word tints + orange current-word highlight
  directly over the source app's text, via AXBoundsForRange (UTF-16 ranges!)
  on a transparent click-through full-screen panel. Re-queries rects per
  word so highlights follow scrolling. Works in any app with real AX text
  support (Word, TextEdit, Notes, native fields).
- `overlay.py` — Live Captions-style floating panel fallback
  (non-activating, click-through, frosted NSVisualEffectView): sentence
  text with the current word highlighted. Rounded corners REQUIRE
  setMaskImage_ — the vibrancy backdrop ignores layer cornerRadius (you get
  a square box behind the corners). Word timing in both modes is estimated
  char-proportionally; Kokoro doesn't expose per-word durations.
- `menubar.py` — rumps for the plain items, AppKit for what rumps can't do:
  a header view (name + status line), a speed NSSlider row, and the Voice
  submenu (built as a raw NSMenu: section headers, right-aligned tags via a
  tab stop, actions on `_Target`). Shortcuts are real key equivalents parsed
  from the config binding (fallback: appended text for non-printable keys).
  `settings.py` calls `_app._refresh()` and `_app._on_voice_change()`; keep
  those names. Shortcuts and Start at Login live in Settings only.
- `icons.py` — the menu bar mark drawn with NSBezierPath in a drawing-handler
  NSImage (template, resolution-independent): the app icon's corner brackets
  plus five bars. `glyph(levels)` sets each bar between a dot and its icon
  height; menubar animates it at 15 fps from `player.level()` while speaking
  (fast attack, slow release) and breathes it, dimmed, while a model loads.
  The image is swapped on the status item's button directly (rumps only
  takes file paths); `_icon_nsimage` seeds rumps before the item exists.
- `login.py` — open at login via SMAppService.mainAppService (works only from
  the bundle, `available()` checks the bundle id); migrates the old
  LaunchAgent plist once.

## Voices & engines
`menubar.VOICE_GROUPS` is the single source of truth for both engines: 41
Kokoro voices (20 US, 8 UK, 13 other-language) plus Qwen3-TTS's 9 preset
speakers, best-first inside each group, Kokoro's labelled with upstream's
quality grade. `VOICES` is the flat flattening of it; the menu builds one
submenu per group, the settings popup one disabled header row per group (so
a row's index is NOT a `VOICES` index — the namespaced voice id rides on the
item's `representedObject`). Picking a voice picks the engine with it;
main.py's `on_voice_change` reloads off the main thread when the engine
actually differs, and the menu says "Downloading…" rather than looking hung
during Qwen3's ~2 GB first fetch.

Measured on an M3 Pro (18 GB), first sentence → RTF → resident:
Kokoro 225 ms → 0.085 → 0.33 GB; Qwen3 1.7B-8bit 1.3 s → 0.48 → 3.1 GB.
Kokoro stays the default because only time-to-first-word is user-visible
(RTF < 1 means the producer stays ahead from sentence two on).

**Never split below a sentence, and for Qwen3 don't split at sentences
either.** Splitting a long opening sentence at a comma was tried to cut
time-to-first-word and rejected: an autoregressive model restarts its
prosody at every call, so a mid-sentence break is audible as a reset.
Streaming solves that without the cost — `tts.stream()` is *one* generation
delivered in ~1 s pieces, so prosody is exactly what the unstreamed call
produces. On a long sentence that moved request→audible from ~6.9 s to
~0.55 s (warm stream); pieces arrive every ~0.48 s carrying ~0.87 s of
audio, so playback never starves.

Because streaming makes latency independent of unit size, `_merge_spans()`
then groups sentences into ~700-char blocks for Qwen3. The register is
re-derived per call, so per-sentence synthesis makes pitch wander between
sentences: measured 33.6 Hz mean drift across a paragraph (73.6 Hz worst
trial) versus 11.8 Hz when it is one generation. Paragraph breaks (blank
line or list marker, per `split.is_hard_break()`) stay hard boundaries; a
bare newline does not. Kokoro keeps synthesizing sentence by sentence — it
has a fixed style vector, so it doesn't drift, and whole-sentence audio is what
per-word highlighting needs.

Kokoro's Japanese (`jf_`/`jm_`) and Chinese (`zf_`/`zm_`) voices are omitted
because misaki's G2P for them needs `pyopenjtalk` / `jieba` + `pypinyin`,
which aren't installed — selecting one would raise `ModuleNotFoundError`
mid-read. Qwen3's Japanese/Korean/Chinese speakers have no such problem
(its G2P is built in) and are listed.

## Memory
Stock Breeze leaves the app at ~6.7 GB after a read; slimmed it idles at
~3.8 GB. Two mechanisms, both verified bit-identical by `tests/breeze_slim.py`
(same seed, same samples; rerun it after any mlx-audio upgrade):
1. `engines._slim_breeze()` drops what reading never touches: the unused
   `embed_text_tokens` table (0.55 GB), the codec's encoder after encoding
   each shipped reference clip once (0.23 GB; also skips that encode per
   read), and the 262k-row text-encoder vocabulary, now read row by row from
   the memory-mapped checkpoint (0.60 GB; clean file-backed pages don't count
   against the app). `DiskRows` takes its values as arguments on purpose: a
   closure over the old module kept the whole table alive.
2. `tts._mlx_worker()` caps MLX's buffer cache at 512 MB and clears it
   whenever the job queue is empty. Uncapped, one long block left ~2 GB of
   freed buffers resident. Measured: no change in synthesis speed.

## The segfault that killed v1 (do not reintroduce)
Kokoro's G2P (misaki) runs a spaCy/thinc model inside **every** `generate()`
call, and v1 also ran its own spaCy sentence splitter on another thread.
thinc's blis kernels segfault (`bli_saxpyv_ex`, EXC_BAD_ACCESS) when two
inferences run concurrently. Three guards now prevent this:
1. no spaCy of our own (regex splitter),
2. `tts.generate()` lock — only one synthesis at a time,
3. `BLIS_NUM_THREADS=1` env var set before thinc loads.

## The second segfault: MLX + short-lived threads (do not reintroduce)
MLX keeps a **thread-local** compiler cache. Its destructor runs from
`_pthread_tsd_cleanup` when a thread exits and frees Python objects without
holding the GIL → `EXC_BAD_ACCESS` in `CompilerCache::~CompilerCache`,
killing the process. Qwen3 inference populates that cache, so a thread that
synthesizes once and then exits is a guaranteed crash — which is what
`player.produce()`'s per-request `synth` thread did: the first clause played,
then the app died mid-read. Kokoro never tripped it (it evidently doesn't
populate the cache), so this only appeared with the second engine.

Guard: `tts._on_mlx_thread()` runs **every** MLX call — loading, warmup and
synthesis — on one permanent daemon thread that never exits, with callers
blocking on the result. Never call MLX directly from a thread that will
finish. The thread is a daemon and is never joined on purpose: daemon
threads are killed at process exit without running TLS destructors, so quit
stays clean too.

## Overlapping reads (⌃⇧R twice) — three ways this deadlocks
Streaming made the second read arrive while the first is still generating
*and* still writing audio, which turned three latent hazards into live bugs.
All three present identically: app alive, menu responsive, no sound ever
again, nothing in the log but "read hotkey: captured N chars".

1. **MLX thread parked on a full queue.** `tts.stream()`'s job must never
   block indefinitely handing pieces over: the preempted request's consumer
   abandons the queue while full. Everything goes through `offer()`, which
   gives up once `cancelled`/`stop` is set, and closing the generator sets
   `cancelled` (that's what the `finally` around the yield loop is for).
2. **Consumer parked waiting for an end-of-stream that was dropped.** The
   mirror image, and the bug introduced by fixing #1 with a `put_nowait`
   sentinel: a full queue means the sentinel never lands. End-of-stream is
   the `finished` Event, and the consumer polls with a timeout — an Event
   cannot be lost.
3. **PortAudio reinitialized under a live stream.** `_refresh_devices()`
   (terminate+initialize) destroys EVERY open stream pointer, and
   `_open_stream()` calls it on a failed open. With two reads in flight that
   kills the playing request's writes (-9986/-9983). It now no-ops while
   `_streams_in_use > 0`, and `_acquire_warm_stream()` checks the stream
   *out* of `_warm_stream` so two requests can never own the same one.

Regression test: scratchpad `preempt.py` — three bursts of four overlapping
reads, then a normal read that must finish, and `tts.generate()` must still
answer afterwards. `faulthandler.dump_traceback_later()` is the tool that
found #2: it showed the producer on `chunks.get()` with the MLX worker idle.

## App bundle & launcher (macos/)
Contents/MacOS/aloud is a small C launcher (launcher.c) that embeds the
bundled interpreter (Py_InitializeFromConfig, isolated: no env, no user
site, no bytecode writes, which would break the signature seal) and runs
Resources/boot.py. The process therefore IS aloud.app: bundle id, TCC
identity, SMAppService and status-item placement all behave like a native
app. (The old shell-script bundle had to spawn Python detached, because a
script-bundle launch left the NSStatusItem unplaced on macOS 26.) The log
line "status item: … frame=(0,0,…)" is normal: the window frame reads 0
there even when placed; query AXExtrasMenuBar children for the real
position (that attribute has no value while a full-screen app hides the
menu bar). The app icon is drawn by macos/make_icon.py from the user's
design into macos/resources/AppIcon.icns; build.sh adds CFBundleIconFile
when it exists.

## Dynamic Island (Live Activity, macOS 27.3+)
- Files:
  - `macos/LiveActivity/Shared/AloudActivity.swift` defines `AloudAttributes` and the aloud:// links. It is compiled into both targets.
  - `Bridge/IslandBridge.swift` becomes `Resources/aloud-island.dylib`. It exposes C entry points that `app/island.py` loads with ctypes.
  - `Widget/AloudWidget.swift` becomes `PlugIns/aloudActivity.appex`, which draws the compact, minimal and expanded views.
- Both Swift targets build with `-module-name aloud`. ActivityKit pairs an activity with its widget by the attributes' qualified name, and the Python host has no Swift module of its own.
- build.sh looks for an Xcode with the 27.3 SDK (`ALOUD_DEVELOPER_DIR`, `~/Downloads/Xcode.app`, `/Applications/Xcode.app`). Without one, it skips the appex and the dylib, and island.py stays a no-op.
- The appex is sandboxed; the app is not.
- The buttons are `Link`s to aloud:// URLs, not App Intents. Widget intents run only for bundles signed by an Apple team.
- Lifecycle, in island.py, driven by player events:
  - The activity starts when a read starts and updates on every sentence and on pause.
  - It ends 10 s after the last sentence, or right away on stop.
  - A read that starts during those 10 s reuses the activity.
  - Config key `island` (default true) turns it off. Call `island.refresh()` after toggling it.
- **"visibility"**: macOS starts an activity only for a *visible* app in front.
  - A background request is refused, and so is an active aloud with no window.
  - The bridge therefore activates aloud, orders front a 4×4-point window at 2 % opacity, retries the request every 20 ms, then closes the window and reactivates the previous app.
  - This takes 60–200 ms ("island: started with aloud briefly in front (N ms…)" in the log).
  - Updates to a running activity need none of this.
  - A refused start is retried when aloud next comes forward.
- **Empty island**: chronod renders the activity only once it has cached the widget's descriptors.
  - For a new non-Apple extension, it caches them only during user-initiated widget discovery (opening "Edit Widgets…").
  - Otherwise it logs "Requested to add extension, but purging instead because we shouldn't cache it".
  - Extensions it has cached before stay cached when they are updated.
  - Symptom: liveactivitiesd and MenuBarAgent create the activity and its compact/minimal/expanded scenes, but chronod never logs "Received payload" for it, and `aloudActivity` never launches.
  - Check with `log show --predicate 'process == "chronod" AND eventMessage CONTAINS "aloud"'`.
- Opening any aloud:// URL through LaunchServices re-registers the app (CoreServicesUIAgent "Caller wants reinitialization"). The appex then gets a new plugin UUID and chronod sees an "Updated extension".
- screencapture does not capture the island's content. Use the system logs above as proof.
- URLs (main.py, `handle_url`):
  - `aloud://read?text=…` (also the test hook, since it needs no Accessibility), `toggle`, `pause`, `resume`, `prev`, `next` and `stop`.
  - After a URL tap, `island.hand_back()` gives the focus back.

## Settings window (app/settings.py)
Opening aloud.app while an instance is running posts the distributed
notification com.helzeiah.aloud.showSettings; the live instance opens the
settings window (also via menu "Settings…"). Toolbar tabs: General (login,
highlighting, Dynamic Island, Accessibility status, downloaded models),
Voices (every voice with a preview button, speed), Shortcuts
(press-to-capture), About. Previews are shipped clips
(app/voices/previews/<engine>-<name>.m4a, made by tools/make_previews.py)
played with NSSound, so they never touch the player's PortAudio stream or
load a model. Closing the window keeps aloud running (it just hides;
releasedWhenClosed=False).

## Config
`~/.config/aloud/config.json` — voice / speed / hotkey_read /
hotkey_stop / captions / island. Hotkey format `"<ctrl>+<shift>+r"`. Voice is `engine:name`.
All editable from the menu or settings. `breeze_temperature` (0.9) is
file-only, as are four Qwen3-only keys:
`qwen_model` (swap in the 0.6B-4bit repo to halve memory), `qwen_language`
(must name the language of the text being read), `qwen_instruct` (free-form
style direction, e.g. "Read calmly, like an audiobook narrator"), and
`qwen_temperature` (0.9 = model default; 0.6 decodes effectively greedily,
making a re-read of the same text byte-identical — it does *not* fix
cross-generation pitch drift, only bigger blocks do).

## Misc
- `prototype.py` (original single-file MVP) and `benchmark.py` are reference
  only; they are not part of the app.
- The bundle is signed with a local self-signed identity: personal use only,
  it can't be notarized or distributed as-is. Breeze TTS 2's weights are
  under a research / non-commercial license.
- PortAudio prints `PaMacCore err='-50'` to stderr when speech is
  interrupted mid-stream; it's harmless noise.
