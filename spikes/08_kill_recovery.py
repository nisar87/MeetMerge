"""Spike 08: crash-safety of the journal WAV. No audio device needed.
 child mode: writes a 16 kHz mono PCM16 WAV in real time (200 ms blocks), flush() every 1 s, prints progress.
 parent mode: starts child, hard-kills it (TerminateProcess) after ~8.5 s, then
   (a) tries to open the file as-is, (b) repairs the header from the file size, reports seconds lost.
Run: uv run python spikes/08_kill_recovery.py
"""
import os, struct, subprocess, sys, time
import numpy as np, soundfile as sf
P = ".tmp/spike08.wav"

def child():
    f = sf.SoundFile(P, "w", 16000, 1, subtype="PCM_16")
    t0 = time.perf_counter(); n = 0; last_flush = 0.0
    block = (np.sin(2*np.pi*440*np.arange(3200)/16000)*8000).astype(np.int16)
    while True:
        f.write(block); n += 3200
        now = time.perf_counter() - t0
        if now - last_flush >= 1.0:
            f.flush(); last_flush = now   # sf_write_sync: header + data pushed to the OS
        time.sleep(max(0, n/16000 - now))

def repair(path):
    size = os.path.getsize(path)
    with open(path, "r+b") as f:
        head = f.read(4096); i = head.find(b"data")
        data_start = i + 8; n = (size - data_start) // 2 * 2
        f.seek(4); f.write(struct.pack("<I", data_start + n - 8))
        f.seek(i + 4); f.write(struct.pack("<I", n)); f.truncate(data_start + n)
    return n / 2 / 16000

if len(sys.argv) > 1: child()
else:
    if os.path.exists(P): os.remove(P)
    pr = subprocess.Popen([sys.executable, __file__, "child"]); t = time.perf_counter()
    time.sleep(8.5); pr.kill(); pr.wait(); alive = time.perf_counter() - t
    print(f"child lived ~{alive:.2f} s (includes ~0.3-1 s interpreter start); file size {os.path.getsize(P)}")
    try:
        d, sr = sf.read(P); print(f"open as-is: OK, {len(d)/sr:.2f} s readable")
    except Exception as e: print("open as-is FAILED:", e)
    secs = repair(P); d, sr = sf.read(P)
    print(f"after header repair: {len(d)/sr:.2f} s readable (computed {secs:.2f}); lost at most {alive - secs:.2f} s")
