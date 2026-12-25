"""Spike 04: miniature of the planned recorder pipeline, to measure drift and cost.

callbacks (PortAudio thread) -> queue -> writer thread (every 200 ms):
  downmix to mono, resample to 16 kHz with soxr (streaming), wall-clock align
  (pad zeros when a stream is behind the clock by > tolerance), write WAV, flush.
A silent keep-alive render stream keeps loopback packets flowing (--no-keepalive to disable).

Measures: device clock rate vs. perf_counter (ppm) for both streams, number of
alignment pads, final length difference between the two files, CPU % and RSS.

Run: uv run python spikes/04_drift_cpu_writer.py --seconds 180
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import threading
import time
from pathlib import Path

import numpy as np
import psutil
import pyaudiowpatch as pyaudio
import soundfile as sf
import soxr

ap = argparse.ArgumentParser()
ap.add_argument("--seconds", type=float, default=180)
ap.add_argument("--no-keepalive", action="store_true")
ap.add_argument("--tone-every", type=float, default=30.0, help="play a 1 s quiet tone every N s (0 = never)")
ap.add_argument("--mic-index", type=int, default=-1)
args = ap.parse_args()

OUT = Path(".tmp") / "spike04"
OUT.mkdir(parents=True, exist_ok=True)
RATE = 16000
TOL = int(0.100 * RATE)

p = pyaudio.PyAudio()
lb = p.get_default_wasapi_loopback()
mic = p.get_device_info_by_index(args.mic_index) if args.mic_index >= 0 else p.get_default_wasapi_device(d_in=True)
out_dev = p.get_default_wasapi_device(d_out=True)
stop = threading.Event()
T0 = time.perf_counter()


class Stream:
    def __init__(self, name, dev):
        self.name, self.dev = name, dev
        self.sr, self.ch = int(dev["defaultSampleRate"]), int(dev["maxInputChannels"])
        self.q: queue.SimpleQueue = queue.SimpleQueue()
        self.rs = soxr.ResampleStream(self.sr, RATE, 1, dtype="float32", quality="HQ")
        self.file = sf.SoundFile(OUT / f"{name}.wav", "w", RATE, 1, subtype="PCM_16")
        self.written = 0
        self.pads: list[tuple[float, int]] = []
        self.trims: list[tuple[float, int]] = []
        self.raw_frames = 0
        self.marks: list[tuple[float, int]] = []  # (t, cumulative raw frames) for clock-rate fit
        self.peak = 0.0
        self.s = p.open(format=pyaudio.paInt16, channels=self.ch, rate=self.sr, input=True,
                        input_device_index=dev["index"], frames_per_buffer=self.sr // 50,
                        stream_callback=self.cb)

    def cb(self, data, n, ti, status):
        self.q.put((time.perf_counter() - T0, data, n))
        return (None, pyaudio.paContinue)

    def drain(self, now: float, final: bool = False):
        while True:
            try:
                t, data, n = self.q.get_nowait()
            except queue.Empty:
                break
            self.raw_frames += n
            self.marks.append((t, self.raw_frames))
            x = np.frombuffer(data, dtype=np.int16).reshape(-1, self.ch).astype(np.float32).mean(axis=1) / 32768.0
            y = self.rs.resample_chunk(x)
            if len(y):
                self.peak = max(self.peak, float(np.abs(y).max()))
                self.file.write(y)
                self.written += len(y)
        expected = int(round(now * RATE))
        deficit = expected - self.written
        if final:
            if deficit > 0:
                self.file.write(np.zeros(deficit, dtype=np.float32)); self.written += deficit
                self.pads.append((now, deficit))
            return
        if deficit > TOL:
            pad = deficit - TOL // 2
            self.file.write(np.zeros(pad, dtype=np.float32))
            self.written += pad
            self.pads.append((round(now, 3), pad))
        elif deficit < -TOL:
            self.trims.append((round(now, 3), -deficit))  # only logged in the spike
        self.file.flush()


def keepalive():
    sr, ch = int(out_dev["defaultSampleRate"]), 2
    s = p.open(format=pyaudio.paInt16, channels=ch, rate=sr, output=True, output_device_index=out_dev["index"])
    z = bytes(sr // 10 * ch * 2)
    while not stop.is_set():
        s.write(z)
    s.close()


def tones():
    if args.tone_every <= 0:
        return
    sr = int(out_dev["defaultSampleRate"])
    t = np.arange(sr) / sr
    w = np.sin(2 * np.pi * 440 * t) * 0.05
    w[:480] *= np.linspace(0, 1, 480); w[-480:] *= np.linspace(1, 0, 480)
    pcm = (np.repeat(w[:, None], 2, axis=1) * 32767).astype(np.int16).tobytes()
    nxt = 5.0
    while not stop.is_set():
        if time.perf_counter() - T0 >= nxt:
            s = p.open(format=pyaudio.paInt16, channels=2, rate=sr, output=True, output_device_index=out_dev["index"])
            s.write(pcm); s.stop_stream(); s.close()
            nxt += args.tone_every
        time.sleep(0.05)


if not args.no_keepalive:
    threading.Thread(target=keepalive, daemon=True).start()
    time.sleep(0.2)
T0 = time.perf_counter()
streams = [Stream("system", lb), Stream("mic", mic)]
threading.Thread(target=tones, daemon=True).start()
proc = psutil.Process(os.getpid())
cpu0 = proc.cpu_times()
rss_max = 0
while (now := time.perf_counter() - T0) < args.seconds:
    for s in streams:
        s.drain(now)
    rss_max = max(rss_max, proc.memory_info().rss)
    time.sleep(0.2)
now = time.perf_counter() - T0
for s in streams:
    s.s.stop_stream(); s.s.close()
for s in streams:
    s.drain(now, final=True)
    s.file.close()
stop.set()
cpu1 = proc.cpu_times()
time.sleep(0.3)
p.terminate()

rep = {"seconds": round(now, 3), "keepalive": not args.no_keepalive,
       "cpu_percent_of_one_core": round(100 * ((cpu1.user + cpu1.system) - (cpu0.user + cpu0.system)) / now, 2),
       "cpu_count": psutil.cpu_count(), "rss_max_mb": round(rss_max / 1e6, 1), "streams": {}}
for s in streams:
    m = np.array(s.marks, dtype=np.float64)
    if len(m) > 10:
        k = len(m) // 10
        slope = np.polyfit(m[k:, 0], m[k:, 1], 1)[0]
        ppm = (slope / s.sr - 1) * 1e6
    else:
        ppm = None
    rep["streams"][s.name] = {
        "device": s.dev["name"], "device_sr": s.sr,
        "raw_seconds": round(s.raw_frames / s.sr, 4),
        "clock_rate_ppm_vs_perf_counter": None if ppm is None else round(float(ppm), 1),
        "file_frames": s.written, "file_seconds": round(s.written / RATE, 4),
        "pads": len(s.pads), "pad_seconds_total": round(sum(x[1] for x in s.pads) / RATE, 3),
        "first_pads": s.pads[:5], "ahead_events": len(s.trims), "peak": round(s.peak, 4),
        "wav_bytes": (OUT / f"{s.name}.wav").stat().st_size,
    }
a, b = (rep["streams"][n]["file_frames"] for n in ("system", "mic"))
rep["length_difference_ms"] = round(abs(a - b) / RATE * 1000, 3)
# FLAC finalize test (no ffmpeg): size + time
for s in streams:
    t = time.perf_counter()
    data, sr = sf.read(OUT / f"{s.name}.wav", dtype="int16")
    sf.write(OUT / f"{s.name}.flac", data, sr, format="FLAC", subtype="PCM_16")
    rep["streams"][s.name]["flac_bytes"] = (OUT / f"{s.name}.flac").stat().st_size
    rep["streams"][s.name]["flac_encode_s"] = round(time.perf_counter() - t, 3)
print(json.dumps(rep, indent=1))
(OUT / "report.json").write_text(json.dumps(rep, indent=1))
