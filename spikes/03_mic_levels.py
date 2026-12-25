"""Spike 03: capture 3 s from every WASAPI input (non-loopback) device and print peak/RMS.
Used to check whether the microphones on this PC deliver a real signal.
Run: uv run python spikes/03_mic_levels.py
"""
import time
import numpy as np
import pyaudiowpatch as pyaudio

p = pyaudio.PyAudio()
w = p.get_host_api_info_by_type(pyaudio.paWASAPI)["index"]
for i in range(p.get_device_count()):
    d = p.get_device_info_by_index(i)
    if d["hostApi"] != w or d["maxInputChannels"] == 0 or d.get("isLoopbackDevice"):
        continue
    buf = []
    try:
        s = p.open(format=pyaudio.paInt16, channels=d["maxInputChannels"], rate=int(d["defaultSampleRate"]),
                   input=True, input_device_index=i, frames_per_buffer=960,
                   stream_callback=lambda b, n, t, st: (buf.append(b), (None, pyaudio.paContinue))[1])
        time.sleep(3)
        s.stop_stream(); s.close()
    except Exception as e:
        print(d["name"], "OPEN FAILED", e); continue
    a = np.frombuffer(b"".join(buf), dtype=np.int16).astype(np.float32)
    print(f"{d['name']!r}: frames={len(a)//d['maxInputChannels']} peak={np.abs(a).max() if len(a) else None} "
          f"rms={np.sqrt((a**2).mean()) if len(a) else None:.2f} unique_values={len(np.unique(a))}")
p.terminate()
