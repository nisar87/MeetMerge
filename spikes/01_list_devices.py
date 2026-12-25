"""Spike 01: list WASAPI devices seen by PyAudioWPatch, and the default loopback + mic.

Run:  uv run python spikes/01_list_devices.py
"""
import pyaudiowpatch as pyaudio

p = pyaudio.PyAudio()
try:
    wasapi = p.get_host_api_info_by_type(pyaudio.paWASAPI)
    print("WASAPI host api:", wasapi["index"], "devices:", wasapi["deviceCount"])
    print("default output idx:", wasapi["defaultOutputDevice"], "default input idx:", wasapi["defaultInputDevice"])
    for i in range(p.get_device_count()):
        d = p.get_device_info_by_index(i)
        if d["hostApi"] != wasapi["index"]:
            continue
        print(
            f"[{i:2}] in={d['maxInputChannels']} out={d['maxOutputChannels']} "
            f"sr={int(d['defaultSampleRate'])} loopback={d.get('isLoopbackDevice')} name={d['name']!r}"
        )
    try:
        lb = p.get_default_wasapi_loopback()
        print("DEFAULT LOOPBACK:", lb["index"], lb["name"], lb["maxInputChannels"], lb["defaultSampleRate"])
    except Exception as e:  # noqa: BLE001
        print("NO DEFAULT LOOPBACK:", type(e).__name__, e)
    try:
        mic = p.get_default_wasapi_device(d_in=True)
        print("DEFAULT MIC:", mic["index"], mic["name"], mic["maxInputChannels"], mic["defaultSampleRate"])
    except Exception as e:  # noqa: BLE001
        print("NO DEFAULT MIC:", type(e).__name__, e)
finally:
    p.terminate()
