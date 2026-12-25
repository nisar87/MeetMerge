"""Spike 02: capture default-output loopback + default mic at the same time.

Plays a quiet 440 Hz tone twice (with silence around it) and measures:
  - do loopback callbacks arrive during silence?  (expected: no)
  - does a "keep-alive" silent render stream make loopback continuous? (--keepalive)
  - does wall-clock gap filling give a file whose length matches the mic and wall clock?
  - where does the tone land in the gap-filled file vs. when it was played?

Run:  uv run python spikes/02_capture_loopback_mic.py [--keepalive] [--seconds 16]
Writes WAV + JSON report into .tmp/spike02[_keepalive]/
"""
from __future__ import annotations

import argparse
import json
import threading
import time
from pathlib import Path

import numpy as np
import pyaudiowpatch as pyaudio
import soundfile as sf

ap = argparse.ArgumentParser()
ap.add_argument("--keepalive", action="store_true")
ap.add_argument("--seconds", type=float, default=16.0)
ap.add_argument("--tones", default="2-4,9-11", help="start-end seconds, comma separated")
ap.add_argument("--amp", type=float, default=0.08)
args = ap.parse_args()

TONES = [tuple(float(x) for x in t.split("-")) for t in args.tones.split(",") if t]
OUT = Path(".tmp") / ("spike02_keepalive" if args.keepalive else "spike02")
OUT.mkdir(parents=True, exist_ok=True)

p = pyaudio.PyAudio()
lb = p.get_default_wasapi_loopback()
mic = p.get_default_wasapi_device(d_in=True)
out_dev = p.get_default_wasapi_device(d_out=True)
print("loopback:", lb["name"], lb["maxInputChannels"], lb["defaultSampleRate"])
print("mic     :", mic["name"], mic["maxInputChannels"], mic["defaultSampleRate"])


class Cap:
    """Collects callbacks; applies wall-clock gap filling."""

    def __init__(self, name: str, dev: dict, tol_s: float = 0.06):
        self.name = name
        self.sr = int(dev["defaultSampleRate"])
        self.ch = int(dev["maxInputChannels"])
        self.dev = dev
        self.tol = int(self.sr * tol_s)
        self.chunks: list[np.ndarray] = []  # gap-filled
        self.raw_frames = 0
        self.filled_frames = 0  # frames of zeros inserted
        self.written = 0
        self.cb: list[tuple[float, int, float, int]] = []  # (t_rel, nframes, adc_time, status)
        self.t0: float | None = None
        self.stream = None

    def _callback(self, in_data, frame_count, time_info, status):
        now = time.perf_counter()
        if self.t0 is None:
            # first buffer: its END is "now"
            self.t0 = now - frame_count / self.sr
        t_rel = now - self.t0
        self.cb.append((t_rel, frame_count, time_info.get("input_buffer_adc_time", 0.0), int(status)))
        expected_end = int(round(t_rel * self.sr))
        gap = expected_end - (self.written + frame_count)
        if gap > self.tol:
            self.chunks.append(np.zeros((gap, self.ch), dtype=np.int16))
            self.written += gap
            self.filled_frames += gap
        a = np.frombuffer(in_data, dtype=np.int16).reshape(-1, self.ch)
        self.chunks.append(a.copy())
        self.written += frame_count
        self.raw_frames += frame_count
        return (None, pyaudio.paContinue)

    def open(self):
        self.stream = p.open(
            format=pyaudio.paInt16,
            channels=self.ch,
            rate=self.sr,
            input=True,
            input_device_index=self.dev["index"],
            frames_per_buffer=self.sr // 50,  # 20 ms
            stream_callback=self._callback,
        )

    def close(self, t_stop: float):
        self.stream.stop_stream()
        self.stream.close()
        if self.t0 is None:  # never got a callback
            return
        expected_end = int(round((t_stop - self.t0) * self.sr))
        gap = expected_end - self.written
        if gap > 0:
            self.chunks.append(np.zeros((gap, self.ch), dtype=np.int16))
            self.written += gap
            self.filled_frames += gap


play_log: list[tuple[float, float]] = []
stop_flag = threading.Event()


def keepalive_thread():
    sr = int(out_dev["defaultSampleRate"])
    ch = min(2, int(out_dev["maxOutputChannels"]))
    s = p.open(format=pyaudio.paInt16, channels=ch, rate=sr, output=True, output_device_index=out_dev["index"])
    z = np.zeros((sr // 10, ch), dtype=np.int16).tobytes()
    while not stop_flag.is_set():
        s.write(z)
    s.stop_stream()
    s.close()


def tone_thread(t_start_wall: float):
    sr = int(out_dev["defaultSampleRate"])
    ch = min(2, int(out_dev["maxOutputChannels"]))
    for a, b in TONES:
        while time.perf_counter() - t_start_wall < a:
            time.sleep(0.002)
        n = int((b - a) * sr)
        t = np.arange(n) / sr
        w = np.sin(2 * np.pi * 440 * t) * args.amp
        ramp = int(0.01 * sr)
        w[:ramp] *= np.linspace(0, 1, ramp)
        w[-ramp:] *= np.linspace(1, 0, ramp)
        pcm = (np.repeat(w[:, None], ch, axis=1) * 32767).astype(np.int16).tobytes()
        s = p.open(format=pyaudio.paInt16, channels=ch, rate=sr, output=True, output_device_index=out_dev["index"])
        t_w = time.perf_counter()
        s.write(pcm)
        play_log.append((t_w, time.perf_counter()))
        s.stop_stream()
        s.close()


caps = [Cap("system", lb), Cap("mic", mic)]
ka = None
if args.keepalive:
    ka = threading.Thread(target=keepalive_thread, daemon=True)
    ka.start()
    time.sleep(0.3)

t_wall0 = time.perf_counter()
for c in caps:
    c.open()
tt = threading.Thread(target=tone_thread, args=(t_wall0,), daemon=True)
tt.start()
time.sleep(args.seconds)
t_stop = time.perf_counter()
for c in caps:
    c.close(t_stop)
stop_flag.set()
tt.join(timeout=5)
if ka:
    ka.join(timeout=2)
p.terminate()

report: dict = {"keepalive": args.keepalive, "wall_seconds": t_stop - t_wall0, "tones_scheduled": TONES, "streams": {}}
for c in caps:
    if not c.chunks:
        print(f"{c.name}: NO DATA AT ALL (0 callbacks)")
        report["streams"][c.name] = {"callbacks": 0}
        continue
    data = np.concatenate(c.chunks)
    sf.write(OUT / f"{c.name}.wav", data, c.sr, subtype="PCM_16")
    times = np.array([x[0] for x in c.cb])
    dts = np.diff(times)
    gaps = [(round(float(times[i]), 3), round(float(dts[i]), 3)) for i in np.where(dts > 0.1)[0]]
    mono = data.astype(np.float32).mean(axis=1) / 32768
    win = c.sr // 10
    nwin = len(mono) // win
    rms = np.sqrt((mono[: nwin * win].reshape(nwin, win) ** 2).mean(axis=1))
    loud = rms > 0.01
    # onsets/offsets of loud regions, in file time
    edges = np.diff(loud.astype(int))
    onsets = [round((i + 1) * 0.1, 2) for i in np.where(edges == 1)[0]]
    offsets = [round((i + 1) * 0.1, 2) for i in np.where(edges == -1)[0]]
    # finer onset: first sample above threshold
    fine = []
    thr = 0.01
    above = np.abs(mono) > thr
    idx = np.where(np.diff(above.astype(int)) == 1)[0]
    last = -10 * c.sr
    for i in idx:
        if i - last > c.sr:  # new burst if >1 s since last
            fine.append(round(i / c.sr + (c.t0 - t_wall0), 4))
        last = i
    info = {
        "sr": c.sr,
        "channels": c.ch,
        "callbacks": len(c.cb),
        "first_callback_after_open_s": round(c.t0 - t_wall0, 3),
        "raw_seconds": round(c.raw_frames / c.sr, 3),
        "zero_filled_seconds": round(c.filled_frames / c.sr, 3),
        "file_seconds": round(len(data) / c.sr, 4),
        "expected_seconds_from_t0": round(t_stop - c.t0, 4),
        "callback_gaps_over_100ms": len(gaps),
        "first_gaps(t,dt)": gaps[:8],
        "max_callback_interval_s": round(float(dts.max()), 3) if len(dts) else None,
        "status_flags_nonzero": sum(1 for x in c.cb if x[3]),
        "overall_rms": round(float(np.sqrt((mono**2).mean())), 5),
        "peak": round(float(np.abs(mono).max()), 4),
        "loud_onsets_file_s": onsets,
        "loud_offsets_file_s": offsets,
        "tone_onsets_wall_s": fine,
        "exact_zero_fraction": round(float((data == 0).all(axis=1).mean()), 4),
    }
    report["streams"][c.name] = info
    print(c.name, json.dumps(info, indent=1))
report["tone_write_wall_s"] = [(round(a - t_wall0, 4), round(b - t_wall0, 4)) for a, b in play_log]
print("tone write() start/end (wall):", report["tone_write_wall_s"])
(OUT / "report.json").write_text(json.dumps(report, indent=1))
