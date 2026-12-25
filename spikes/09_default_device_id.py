"""Spike 09: read the Windows default render/capture endpoint id + friendly name via Core Audio (pycaw/comtypes).
Planned use: poll once per second while recording to detect a default-device change (REC-6).
Measures the cost of one poll."""
import time
from pycaw.pycaw import AudioUtilities, IMMDeviceEnumerator
from pycaw.constants import CLSID_MMDeviceEnumerator
import comtypes
comtypes.CoInitialize()
enum = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, comtypes.CLSCTX_INPROC_SERVER)
def default_id(flow):  # 0 = render, 1 = capture ; role 0 = console
    return enum.GetDefaultAudioEndpoint(flow, 0).GetId()
t = time.perf_counter()
for _ in range(100): r, c = default_id(0), default_id(1)
print(f"one poll (render+capture): {(time.perf_counter()-t)*10:.3f} ms")
print("render id :", r); print("capture id:", c)
names = {d.id: d.FriendlyName for d in AudioUtilities.GetAllDevices()}
print("render name :", names.get(r)); print("capture name:", names.get(c))
