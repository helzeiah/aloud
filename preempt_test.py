"""Double/triple reads: does the MLX thread survive being preempted?"""
import os, threading, time
os.environ.setdefault("BLIS_NUM_THREADS", "1")
from app import config, player, tts

config.load()
print("voice:", config.get("voice"), flush=True)

TEXT = ("Deckard hanging off a ledge by his fingers, Roy reaches down and pulls him back up, "
        "which Sorensen notes as the criminal showing magnanimity while the authority behaves "
        "badly (122). Deckard had just killed Zhora and Pris, and had been hunting Roy all "
        "night, and Roy had maybe four minutes left to live.")

done = threading.Event()
player.init(on_start=lambda: None, on_done=lambda: done.set(),
            on_sentence=lambda *a: None, on_word=lambda *a: None)
tts.ensure()

# 1. Fire a burst of reads on top of each other, exactly like leaning on the
#    hotkey: each one preempts a generation that is mid-flight.
for round_ in range(3):
    for i in range(4):
        done.clear()
        player.request(TEXT, None, 0)
        time.sleep(1.2)          # let audio start, then interrupt it
    print(f"  burst {round_}: fired 4 overlapping reads", flush=True)
    player.stop()
    time.sleep(1.0)

# 2. After all that abuse, a normal read must still work end to end.
done.clear()
t0 = time.perf_counter()
player.request(TEXT, None, 0)
ok = done.wait(timeout=90)
elapsed = time.perf_counter() - t0
print(f"\n  final read completed={ok} in {elapsed:.1f}s", flush=True)

# 3. And the MLX thread must still answer.
t0 = time.perf_counter()
audio = tts.generate("Still alive.").audio
print(f"  MLX thread responsive: {len(audio)/24000:.2f}s of audio in "
      f"{(time.perf_counter()-t0)*1000:.0f} ms", flush=True)
print("PASS" if ok else "FAIL — playback never finished", flush=True)
