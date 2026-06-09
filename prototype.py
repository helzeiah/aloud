"""
aloud — select text anywhere, press Ctrl+Shift+R to hear it read aloud.

First run: macOS will prompt for Accessibility permission for Terminal.
Go to System Settings → Privacy & Security → Accessibility → enable Terminal.
Then re-run this script.
"""

import queue
import threading
import time

import spacy

import Quartz
import sounddevice as sd
from AppKit import NSApplication, NSApplicationActivationPolicyAccessory, NSPasteboard, NSWorkspace
from ApplicationServices import (
    AXUIElementCreateApplication,
    AXUIElementCopyAttributeValue,
    kAXFocusedUIElementAttribute,
    kAXSelectedTextAttribute,
)
from pynput import keyboard
from kokoro_mlx import KokoroTTS

# Hide from Dock — run as a background agent
NSApplication.sharedApplication().setActivationPolicy_(NSApplicationActivationPolicyAccessory)

HOTKEY = "<ctrl>+<shift>+r"
SR     = 24000  # sample rate

# ── Change VOICE to any of these ────────────────────────────────────────────
# American female : af_heart  af_bella  af_nicole  af_sarah  af_sky
# American male   : am_adam   am_michael
# British female  : bf_emma   bf_isabella
# British male    : bm_george bm_lewis
VOICE  = "af_sky"
SPEED  = 1.1   # 0.5 = half speed, 1.5 = 50% faster, etc.


# ── Startup ──────────────────────────────────────────────────────────────────

print("Loading Kokoro MLX...", flush=True)
t0  = time.perf_counter()
tts = KokoroTTS.from_pretrained()
print(f"  loaded     {(time.perf_counter()-t0)*1000:.0f} ms", flush=True)

print("Warming up (one-time JIT)...", flush=True)
t0 = time.perf_counter()
tts.generate(text="ready", voice=VOICE, speed=SPEED, sample_rate=SR)
print(f"  warmup     {(time.perf_counter()-t0)*1000:.0f} ms", flush=True)

print("Loading spaCy sentence splitter...", flush=True)
t0  = time.perf_counter()
_nlp = spacy.load("en_core_web_sm")
print(f"  loaded     {(time.perf_counter()-t0)*1000:.0f} ms", flush=True)

print(f"\nReady — select text, press Ctrl+Shift+R.\n", flush=True)


# ── Text capture ──────────────────────────────────────────────────────────────

def get_selected_text_accessibility() -> str:
    """
    Read selected text directly from the frontmost app via Accessibility API.
    ~3ms when it works. Falls back to clipboard for Chrome/Safari web content.
    """
    try:
        pid     = NSWorkspace.sharedWorkspace().frontmostApplication().processIdentifier()
        ax_app  = AXUIElementCreateApplication(pid)
        err, focused = AXUIElementCopyAttributeValue(ax_app, kAXFocusedUIElementAttribute, None)
        if err or focused is None:
            return ""
        err, text = AXUIElementCopyAttributeValue(focused, kAXSelectedTextAttribute, None)
        if err or not text:
            return ""
        return str(text).strip()
    except Exception:
        return ""


def get_selected_text_clipboard() -> str:
    """
    Simulate Cmd+C via Quartz (lower overhead than pynput) and poll
    NSPasteboard.changeCount() every 1ms until the clipboard is updated.
    """
    pb        = NSPasteboard.generalPasteboard()
    old_count = pb.changeCount()
    old_text  = pb.stringForType_("public.utf8-plain-text") or ""

    # Post Cmd+C directly through Quartz — faster than pynput's key controller
    src  = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStateCombinedSessionState)
    down = Quartz.CGEventCreateKeyboardEvent(src, 0x08, True)   # 0x08 = 'c'
    up   = Quartz.CGEventCreateKeyboardEvent(src, 0x08, False)
    Quartz.CGEventSetFlags(down, Quartz.kCGEventFlagMaskCommand)
    Quartz.CGEventSetFlags(up,   Quartz.kCGEventFlagMaskCommand)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, down)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, up)

    # Poll every 1ms — return as soon as Chrome writes
    deadline = time.perf_counter() + 0.15
    while time.perf_counter() < deadline:
        time.sleep(0.001)
        if pb.changeCount() != old_count:
            break

    text = (pb.stringForType_("public.utf8-plain-text") or "").strip()

    pb.clearContents()
    if old_text:
        pb.setString_forType_(old_text, "public.utf8-plain-text")

    return text


def get_selected_text() -> str:
    text = get_selected_text_accessibility()
    if not text:
        t0   = time.perf_counter()
        text = get_selected_text_clipboard()
        print(f"  clipboard   {(time.perf_counter()-t0)*1000:.0f}ms", flush=True)
    else:
        print(f"  via AX API  (fast)", flush=True)
    return text


# ── Speech ────────────────────────────────────────────────────────────────────

def split_sentences(text: str) -> list[str]:
    # spaCy handles abbreviations (Dr., e.g., 3.14) correctly — unlike regex.
    # Splits at sentence boundaries only, preserving full clause context for
    # natural intonation and prosody.
    return [s.text.strip() for s in _nlp(text).sents if s.text.strip()]


def speak(text: str, t_hotkey: float = None):
    sd.stop()

    sentences = split_sentences(text)
    print(f"  {len(sentences)} chunk(s), {len(text)} chars", flush=True)

    first_played = False
    audio_q: queue.Queue = queue.Queue(maxsize=2)

    def producer():
        for sentence in sentences:
            t0     = time.perf_counter()
            result = tts.generate(text=sentence, voice=VOICE, speed=SPEED, sample_rate=SR)
            synth  = (time.perf_counter() - t0) * 1000
            dur    = len(result.audio) / SR * 1000
            print(
                f"  synth {synth:.0f}ms → {dur:.0f}ms audio  (RTF {synth/dur:.2f})",
                flush=True,
            )
            audio_q.put(result.audio)
        audio_q.put(None)

    threading.Thread(target=producer, daemon=True).start()

    while True:
        audio = audio_q.get()
        if audio is None:
            break
        if not first_played and t_hotkey is not None:
            total = (time.perf_counter() - t_hotkey) * 1000
            print(f"  ── hotkey→audio: {total:.0f}ms ──", flush=True)
            first_played = True
        sd.play(audio, SR)
        sd.wait()


# ── Hotkey ────────────────────────────────────────────────────────────────────

def on_hotkey():
    t_hotkey = time.perf_counter()

    t0     = time.perf_counter()
    text   = get_selected_text()
    t_grab = (time.perf_counter() - t0) * 1000

    if not text:
        print("Nothing selected.", flush=True)
        return

    preview = text[:60] + ("…" if len(text) > 60 else "")
    print(f'\n"{preview}"', flush=True)
    print(f"  grab        {t_grab:.0f}ms", flush=True)

    threading.Thread(target=speak, args=(text, t_hotkey), daemon=True).start()


with keyboard.GlobalHotKeys({HOTKEY: on_hotkey}) as h:
    h.join()
